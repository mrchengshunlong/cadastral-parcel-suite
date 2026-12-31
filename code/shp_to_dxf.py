"""SHP -> true-coordinate DXF, with separately identified trial annotations.

Run with ArcGIS Pro's propy.bat. No input geometry is simplified or repaired.
Control-point thinning only selects candidates; it never replaces source rings.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import replace
from functools import lru_cache
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

from runtime_paths import resource_root,cache_root

ROOT = resource_root()
os.environ.setdefault("XDG_CACHE_HOME", str(cache_root()))
os.environ.setdefault("MPLCONFIGDIR", str(cache_root() / "matplotlib"))
if sys.version_info[:2]==(3,9) and not getattr(sys,'frozen',False):
    sys.path[:0] = [str(ROOT / "code" / "_vendor_cad"), str(ROOT / "code" / "_vendor")]
# This Pro installation preloads certifi_win32. Redirect only its process-local
# cache destination; keep the original certificate sources and TLS validation.
if "certifi_win32.wincerts" in sys.modules:
    certificate_cache = ROOT / "output" / ".cache"
    certificate_cache.mkdir(parents=True, exist_ok=True)
    sys.modules["certifi_win32.wincerts"].PEM_PATH = str(certificate_cache / "certifi.pem")

import ezdxf
import shapefile
from pyproj import CRS
from ezdxf.enums import TextEntityAlignment
from PIL import ImageFont
from shapely.affinity import scale as scale_geometry
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box, mapping, shape
from shapely.validation import explain_validity
from shapely.ops import nearest_points, polylabel, unary_union
from shapely.prepared import prep

from labeling import (LabelRequest, layout_labels, near_anchor_association_valid,
                      peripheral_region, request_leader_obstacle_conflicts, leaders_conflict, association_peers)
from template_dxf import template_spec, prepare_template
from thinning import compute_thinning_report, select_control_vertices
from control_rules import uniform_point_diameter, refine_control_points, complete_junctions
from owner_groups import consolidate_owner_labels
from settings import choose_target, field_value, load_profile, owner_text
from settings import boundary_owner_text
from settings import SEPARATOR_LINEWEIGHT,LEADER_LINEWEIGHT,SEPARATOR_HALF_MM
from cartographic_text import wrap_owner_name
from neighbors import build_neighbor_context, _polygon_parts
try:
    from sep_neighbor_harmony import (
        sites_from_context, refine_azimuths_with_labels, apply_report_to_separators,
        stub_passes_audit, divider_tail_is_readable,
    )
except ImportError:  # pragma: no cover
    sites_from_context = refine_azimuths_with_labels = apply_report_to_separators = None
    stub_passes_audit = None
from adjoining import junction_locks, line_parts, summarize_adjoining
from numbering import merge_reference_with_hole_candidates
from placement_rules import clean_four_side_regions, four_side_regions, northwest_start, significant_turns
from display_rules import (remove_clear_owner_leaders, adapt_separator_lengths,
                           remove_floating_separator_parts, repair_owner_associations, trim_winding_separator_tails,
                           ensure_separator_visibility)


def dump_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def iter_rings(geometry):
    """Yield (part, role, ring, open coordinates); never join disjoint parts."""
    polygons = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    for part, polygon in enumerate(polygons):
        yield part, "outer", 0, list(polygon.exterior.coords)[:-1]
        for ring, interior in enumerate(polygon.interiors, 1):
            yield part, "hole", ring, list(interior.coords)[:-1]


def read_source(path):
    wkt = path.with_suffix(".prj").read_text(encoding="utf-8-sig")
    sr = CRS.from_wkt(wkt)
    if not sr.is_projected or any(abs(axis.unit_conversion_factor - 1) > 1e-10 for axis in sr.axis_info):
        raise ValueError("A known projected CRS in metres is required; no CRS guessing or reprojection.")
    cpg = path.with_suffix(".cpg")
    encodings = [cpg.read_text(encoding="utf-8-sig").strip()] if cpg.exists() else ["utf-8", "gb18030"]
    for encoding in encodings:
        try:
            with shapefile.Reader(str(path), encoding=encoding) as reader:
                if reader.shapeType != shapefile.POLYGON:
                    raise ValueError("This trial accepts 2D polygon SHP only; no implicit Z/M flattening.")
                records = list(reader.iterShapeRecords())
            break
        except UnicodeDecodeError:
            if encoding == encodings[-1]:
                raise
    features = []
    for oid, record in enumerate(records):
        geometry = shape(record.shape.__geo_interface__)
        if geometry.geom_type not in ("Polygon", "MultiPolygon") or geometry.is_empty or not geometry.is_valid:
            raise ValueError("Invalid or unsupported polygon at source record %s; input was not repaired." % oid)
        features.append({"oid": oid, "geometry": geometry, "attributes": record.record.as_dict()})
    return features, {"name": sr.name, "wkid": sr.to_epsg(), "unit": "metre",
                      "cad_x": "Easting / survey Y", "cad_y": "Northing / survey X",
                      "wkt": wkt,
                      "encoding": encoding}


def read_reference_points(path):
    """Read this supplied coordinate-table schema, preserving source values."""
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not {"name", "easting", "northing"}.issubset(reader.fieldnames or []):
                raise ValueError("Reference CSV requires name,easting,northing columns in metres")
            result, names = [], {}
            for row in reader:
                name = row["name"].strip()
                xy = (float(row["easting"]), float(row["northing"]))
                if not name or not all(math.isfinite(value) for value in xy):
                    raise ValueError("Reference names and coordinates must be nonempty and finite")
                if name in names:
                    if xy != names[name]:
                        raise ValueError("Conflicting duplicate point number " + name)
                    continue
                names[name] = xy
                result.append({"name": name, "xy": xy, "source": "reference_csv"})
        if not result:
            raise ValueError("Reference CSV is empty")
        return result
    from openpyxl import load_workbook
    workbook = load_workbook(str(path), read_only=True, data_only=True)
    points = {}
    for sheet in workbook:
        for row in sheet.iter_rows(values_only=True):
            if len(row) < 4 or not isinstance(row[1], str) or not re.fullmatch(r"[JT]\d+", row[1].strip()):
                continue
            name = row[1].strip()
            if not isinstance(row[2], (float, int)) or not isinstance(row[3], (float, int)):
                raise ValueError("Missing coordinate for reference point " + name)
            value = {"name": name, "xy": (float(row[3]), float(row[2])), "source": "reference_table"}
            if name in points and points[name]["xy"] != value["xy"]:
                raise ValueError("Conflicting duplicate point number " + name)
            points[name] = value
    workbook.close()
    if not points:
        raise ValueError("No J/T points found in columns B/C/D of the supplied table.")
    return list(points.values())


def make_control_points(geometry, tolerance, locked_by_ring=None, prefix="J", start_policy='northwest',
                        preserve_turns=False, turn_threshold=60, include_report=True):
    points, reports = [], []
    selected_rings = {}
    number = 1
    for part, role, ring, coords in iter_rings(geometry):
        # A clockwise source outer ring is retained; holes retain their source
        # winding. Winding is geometry metadata, not a claimed numbering rule.
        junctions = set((locked_by_ring or {}).get((part, ring), ()))
        start, start_reason = northwest_start(coords, junctions if start_policy == 'northwest_junction' else ())
        turns = significant_turns(coords, tolerance, turn_threshold) if preserve_turns else {}
        locked = junctions | set(turns)
        indices = select_control_vertices(coords, tolerance, start=start, locked=locked)
        selected_rings.setdefault(part, {})[ring] = [coords[index] for index in indices]
        if include_report:
            reports.append({"part": part, "role": role, "ring": ring,
                            "locked_vertex_indices": sorted(locked), 'junction_indices': sorted(junctions),
                            'significant_turns': turns, 'start_index': start, 'start_reason': start_reason,
                            **compute_thinning_report(coords, indices)})
        for index in indices:
            points.append({"name": "%s%d" % (prefix, number), "xy": coords[index], "source": "trial_thinning",
                           "part": part, "role": role, "ring": ring, "vertex_index": index,
                           'retention_reason': ('junction' if index in junctions else 'significant_turn' if index in turns
                                                else start_reason if index == start else 'curve_control')})
            number += 1
    if include_report:
        candidate_parts = [Polygon(rings[0], [rings[i] for i in sorted(rings) if i])
                           for rings in selected_rings.values()]
        candidate = candidate_parts[0] if len(candidate_parts) == 1 else MultiPolygon(candidate_parts)
        for report in reports:
            report["combined_candidate_valid"] = bool(candidate.is_valid)
            report["combined_candidate_validity_reason"] = explain_validity(candidate)
            report["combined_check_scope"] = "candidate chords only; exported source boundary is unchanged"
    return points, reports


_TTF_FAMILY_MAP = {
    "simsun.ttc": "宋体",
    "simkai.ttf": "楷体",
    "simhei.ttf": "黑体",
    "msyh.ttc": "微软雅黑",
    "deng.ttf": "等线",
    "arial.ttf": "Arial",
}


def _apply_ttf_style(doc, name, filename):
    family = _TTF_FAMILY_MAP.get(str(filename).lower(), Path(str(filename)).stem)
    if name not in doc.styles:
        st = doc.styles.new(name, dxfattribs={"font": filename, "bigfont": ""})
    else:
        st = doc.styles.get(name)
        st.dxf.font = filename
        st.dxf.bigfont = ""
    try:
        st.set_extended_font_data(family, italic=False, bold=False)
    except Exception:
        pass
    return st


def new_document(profile=None, document=None):
    drawing = (profile or load_profile())["drawing"]
    doc = document if document is not None else ezdxf.new("R2010")
    doc.units = 6  # metres; model coordinates are never scaled to fit the page
    doc.header["$MEASUREMENT"] = 1
    doc.header["$DWGCODEPAGE"] = "ANSI_936"
    doc.encoding = "gbk"
    doc.header["$LWDISPLAY"] = True
    if "PARCEL_TRIAL" not in doc.appids:
        doc.appids.new("PARCEL_TRIAL")
    pb_lw = int(drawing.get("parcel_boundary_lineweight", 30) or 30)
    for name, color, weight in (("PARCEL_BOUNDARY", 1, pb_lw), ("CONTEXT", 8, 15),
                                ("JZD", 7, 15), ("POINT_LABEL", 7, 15),
                                ("OWNER_LABEL", 7, 15), ("LEADER", 8, LEADER_LINEWEIGHT), ("OWNER_BRANCH", 8, LEADER_LINEWEIGHT),
                                ("FRAME", 7, 20), ("NOTE", 7, 15), ("QA", 6, 20),
                                ("NEIGHBOR_SEPARATOR", 7, SEPARATOR_LINEWEIGHT), ("SCHEMATIC_SEPARATOR", 8, SEPARATOR_LINEWEIGHT)):
        if name not in doc.layers:
            doc.layers.new(name, dxfattribs={"color": color, "lineweight": weight})
        elif name in ('NEIGHBOR_SEPARATOR','SCHEMATIC_SEPARATOR','LEADER','OWNER_BRANCH'):
            doc.layers.get(name).dxf.lineweight=weight
    _apply_ttf_style(doc, "CJK", drawing["cjk_font"])
    _apply_ttf_style(doc, "LATIN", drawing["latin_font"])
    _apply_ttf_style(doc, "宋体", drawing["cjk_font"])
    return doc


def write_rings(model, geometry, layer, oid):
    for part, role, ring, coords in iter_rings(geometry):
        entity = model.add_lwpolyline(coords, close=True, dxfattribs={"layer": layer})
        entity.set_xdata("PARCEL_TRIAL", [(1000, str(oid)), (1000, role), (1070, part), (1070, ring)])


def verify_geometry(doc, features):
    exported = [e for e in doc.modelspace().query("LWPOLYLINE") if e.has_xdata("PARCEL_TRIAL")]
    expected = [(feature["oid"], part, role, ring, coords)
                for feature in features for part, role, ring, coords in iter_rings(feature["geometry"])]
    if len(exported) != len(expected):
        raise AssertionError("Input/output ring count mismatch")
    max_error = 0.0
    for entity, (oid, part, role, ring, coords) in zip(exported, expected):
        actual = list(entity.get_points("xy"))
        if not entity.closed or len(actual) != len(coords):
            raise AssertionError("Ring closure/vertex count mismatch")
        errors = [math.dist(a, b) for a, b in zip(actual, coords)]
        max_error = max(max_error, max(errors))
        if entity.get_xdata("PARCEL_TRIAL")[0].value != str(oid):
            raise AssertionError("Feature identity mismatch")
    if max_error > 1e-8:
        raise AssertionError("Coordinate mismatch: %s m" % max_error)
    auditor = doc.audit()
    if auditor.has_errors:
        raise AssertionError("DXF audit reported severe errors")
    return {"feature_count": len(features), "ring_count": len(expected),
            "unique_vertex_count": sum(len(item[4]) for item in expected),
            "max_coordinate_error_m": max_error, "dxf_audit_errors": len(auditor.errors),
            "dxf_audit_fixes": len(auditor.fixes)}


def _centered_text_width(value, height, style="CJK", profile=None):
    """Estimate exact AutoCAD glyph width so DXF group-10 insert matches bottom-left."""
    text = str(value or "")
    if not text or height <= 0:
        return 0.0
    try:
        drawing = (profile or load_profile())["drawing"]
        filename = drawing["latin_font"] if style == "LATIN" else drawing["cjk_font"]
        font = drawing_font(filename)
        cap = font.getbbox("X")
        cap_h = cap[3] - cap[1]
        if cap_h > 0:
            raw = font.getlength(text) / cap_h * float(height)
            return raw * (1.06 if style == "LATIN" else 0.98)
    except Exception:
        pass
    return len(text) * float(height) * (0.6 if style == "LATIN" else 1.0)


def add_text(model, value, center, height, layer="NOTE", style="CJK", rotation=0):
    entity = model.add_text(
        value,
        dxfattribs={"height": height, "style": style, "layer": layer, "rotation": rotation},
    ).set_placement(center, align=TextEntityAlignment.MIDDLE_CENTER)
    half_w = _centered_text_width(value, float(height), style) * 0.5
    half_h = float(height) * 0.5
    if rotation:
        rad = math.radians(rotation)
        ca, sa = math.cos(rad), math.sin(rad)
        ins_x = center[0] - half_w * ca + half_h * sa
        ins_y = center[1] - half_w * sa - half_h * ca
    else:
        ins_x = center[0] - half_w
        ins_y = center[1] - half_h
    entity.dxf.insert = (ins_x, ins_y, 0.0)
    return entity


def point_symbol_plan(points, geometry, unit, profile):
    """User-authorized small circles on tiny holes only; never move a source point."""
    drawing = profile['drawing']
    ordinary = drawing['point_diameter_mm']
    uniform = (uniform_point_diameter(points, unit, unit * 1000,
        drawing['parcel_min_point_diameter_mm'], drawing['parcel_max_point_diameter_mm'])
        if drawing.get('point_symbol_mode') == 'parcel_uniform' else None)
    by_ring, exceptions = {}, []
    for part, role, ring, coords in iter_rings(geometry):
        x0, y0, x1, y1 = Polygon(coords).bounds
        spans = ((x1 - x0) / unit, (y1 - y0) / unit)
        diameter = ordinary if uniform is None else uniform
        if (uniform is None and drawing['tiny_hole_symbols'] and role == 'hole' and
                max(spans) < drawing['tiny_hole_max_span_mm']):
            diameter = min(ordinary, max(drawing['tiny_hole_min_diameter_mm'],
                min(spans) * drawing['tiny_hole_diameter_fraction']))
        by_ring[part, ring] = diameter
        if uniform is None and diameter < ordinary:
            names = [p['name'] for p in points if point_ring(p, geometry)[:2] == (part, ring)]
            exceptions.append({'part': part, 'ring': ring, 'role': role,
                'width_mm': spans[0], 'height_mm': spans[1], 'ordinary_diameter_mm': ordinary,
                'diameter_mm': diameter, 'point_names': names,
                'reason': 'user_authorized_tiny_hole_symbol_reduction', 'source_coordinates_unchanged': True})
    symbols = []
    for point in points:
        part, ring, _ = point_ring(point, geometry)
        diameter = by_ring[part, ring]
        ratio = diameter / ordinary
        # DXF lineweights use discrete hundredths of a millimetre.
        weight = min((5, 9, 13, 15), key=lambda w: abs(w - max(5, 15 * ratio)))
        symbols.append({'name': point['name'], 'xy': point['xy'], 'part': part, 'ring': ring,
            'diameter_mm': diameter, 'lineweight_mm': weight / 100,
            'center_dot_diameter_mm': max(.06, .2 * ratio)})
    return symbols, exceptions


def add_point_symbol(model, xy, unit, profile, symbol=None):
    diameter = symbol['diameter_mm'] if symbol else profile['drawing']['point_diameter_mm']
    attributes = {'layer': 'JZD'}
    if symbol:
        attributes['lineweight'] = round(symbol['lineweight_mm'] * 100)
    model.add_circle(xy, diameter * unit / 2, dxfattribs=attributes)
    center = model.add_hatch(color=7, dxfattribs={"layer": "JZD"})
    dot = symbol['center_dot_diameter_mm'] if symbol else .2
    center.paths.add_edge_path().add_arc(center=xy, radius=dot * unit / 2, start_angle=0, end_angle=360)


@lru_cache(maxsize=16)
def drawing_font(filename):
    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for cand in (filename, "msyh.ttc", "simsun.ttc", "simhei.ttf", "arial.ttf"):
        p = fonts_dir / cand
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), 1000)
            except OSError:
                continue
    return ImageFont.truetype(str(fonts_dir / filename), 1000)


def font_width(text, height, style, profile=None):
    drawing = (profile or load_profile())["drawing"]
    filename = drawing["latin_font"] if style == "LATIN" else drawing["cjk_font"]
    return normalized_font_width(text,filename)*height


@lru_cache(maxsize=8192)
def normalized_font_width(text,filename):
    font = drawing_font(filename)
    cap = font.getbbox("X")
    return font.getlength(text) / (cap[3] - cap[1]) * 1.08


@lru_cache(maxsize=8192)
def point_ink_bounds(text,filename):
    """Exact DXF glyph bounds at cap height one and middle-center alignment."""
    from ezdxf.addons import text2path
    from ezdxf.fonts import fonts
    from ezdxf.path import bbox
    paths=text2path.make_paths_from_str(text,fonts.get_font_face(filename),size=1,
        align=TextEntityAlignment.MIDDLE_CENTER)
    bounds=bbox(paths,fast=False)
    return bounds.extmin.x,bounds.extmin.y,bounds.extmax.x,bounds.extmax.y


def point_text_envelope(text,height,profile=None):
    """Cover the actual J glyphs; ordinary scene clearance is applied later."""
    drawing=(profile or load_profile())['drawing']
    x0,y0,x1,y1=point_ink_bounds(text,drawing['latin_font'])
    return (2*max(abs(y0),abs(y1))+.02)*height,(2*max(abs(x0),abs(x1))+.02)*height


def point_request_at_font(request,height,profile):
    box_height,box_width=point_text_envelope(request.text,height,profile)
    return replace(request,height=box_height,width=box_width)


def template_path(profile):
    value = profile["drawing"]["template"]
    return (ROOT / value).resolve() if value else None


@lru_cache(maxsize=16)
def template_window_size(path, base_scale, modified_ns):
    return tuple(template_spec(path, base_scale)['window_mm'])


def map_frame(geometry, profile=None, scale_override=None):
    drawing = (profile or load_profile())["drawing"]
    path = template_path(profile or load_profile())
    width, height = (template_window_size(str(path), drawing["template_base_scale"], path.stat().st_mtime_ns)
                     if path else drawing["frame_mm"])
    x0, y0, x1, y1 = geometry.bounds
    rings = list(iter_rings(geometry))
    complex_parcel = sum(len(coords) for _, _, _, coords in rings) >= 200 or sum(role == 'hole' for _, role, _, _ in rings) >= 3
    side = drawing['complex_side_margin_mm'] if complex_parcel else drawing['side_margin_mm']
    vertical = drawing['vertical_margin_mm']
    if width <= 2 * side or height <= 2 * vertical:
        raise ValueError('Annotation margins leave no room inside the map window')
    for scale in ([scale_override] if scale_override is not None else drawing["scales"]):
        unit = scale / 1000
        if x1 - x0 < (width - 2 * side) * unit and y1 - y0 < (height - 2 * vertical) * unit:
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            return scale, box(cx - width / 2 * unit, cy - height / 2 * unit,
                              cx + width / 2 * unit, cy + height / 2 * unit)
    raise ValueError("Parcel too large for this trial's A4 map scales")


def point_ring(point, geometry):
    """Return the original closed ring associated with a point, without snapping."""
    parts = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    if point.get("part") is not None and point.get("ring") is not None:
        part, ring = point["part"], point["ring"]
    else:
        _, part, ring = min((source.distance(Point(point["xy"])), p, r)
                            for p, polygon in enumerate(parts)
                            for r, source in enumerate([polygon.exterior, *polygon.interiors]))
    polygon = parts[part]
    return part, ring, polygon.exterior if ring == 0 else polygon.interiors[ring - 1]


_POINT_ALLOWED_CACHE = {}


def point_allowed_region(point, geometry, frame, band):
    part, ring, source = point_ring(point, geometry)
    fb = frame.bounds
    is_rect = (
        frame.geom_type == "Polygon"
        and not frame.interiors
        and len(frame.exterior.coords) == 5
        and abs(frame.area - (fb[2] - fb[0]) * (fb[3] - fb[1])) <= 1e-4
    )
    frame_key = tuple(round(float(v), 5) for v in fb) if is_rect else id(frame)
    key = (id(geometry), frame_key, part, ring, round(float(band), 5))
    hit = _POINT_ALLOWED_CACHE.get(key)
    if hit is not None and hit[0] is geometry and (is_rect or hit[1] is frame):
        return hit[2]
    parts = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    region = peripheral_region(source, frame, band)
    if ring:
        region = region.intersection(parts[part])
    else:
        region = region.difference(unary_union(parts) if len(parts) > 1 else parts[0])
    if len(_POINT_ALLOWED_CACHE) > 1024:
        _POINT_ALLOWED_CACHE.clear()
    _POINT_ALLOWED_CACHE[key] = (geometry, frame, region)
    return region


def owner_region_component(visible, source):
    """Ignore overlay-only lines when choosing an interior label anchor."""
    components=_polygon_parts(visible) or _polygon_parts(source)
    if not components:raise ValueError('邻名对应区域没有面几何。')
    return max(components,key=lambda p:p.area)


def fill_template_values(model, report, main, profile, scale):
    unit = scale / 1000
    area = float(main["geometry"].area)
    area_text = "%.2f 平方米" % area
    report["header_area"] = {"value_m2": area, "display": area_text,
                             "basis": "computed_geometry",
                             "source_field": None}
    attrs = main.get("attributes") or {}
    tfh_text = str(attrs.get("TFH") or "").strip()
    if not tfh_text and main.get("geometry") is not None:
        from djdcb_docx import compute_grid_tfh
        tfh_text = compute_grid_tfh(main["geometry"])
    values = {"宗地编号：": str(field_value(main, profile, "parcel_id") or ""),
              "地籍图号：": tfh_text, "权利人：": owner_text(main, profile),
              "宗地面积：": area_text,
              "1:": str(scale)}
    placeholders = report["placeholders"]
    right_x = placeholders["权利人："]["insert"][0]
    height = 3.0 * unit
    # Labels and filled values share one font/height and row baseline.
    while True:
        fields = []
        fits = True
        for prefix in ("宗地编号：", "地籍图号：", "权利人：", "宗地面积："):
            item = placeholders[prefix]
            row_prefix = "宗地编号：" if prefix in ("宗地编号：", "权利人：") else "地籍图号："
            y = placeholders[row_prefix]["insert"][1]
            x = item["insert"][0] + font_width(item.get("label", prefix), height, "CJK", profile) + 1.5 * unit
            end = right_x - 3 * unit if prefix in ("宗地编号：", "地籍图号：") else report["transformed_window_bounds"][2] - 3 * unit
            chars = max(2, int((end - x) / font_width("国", height, "CJK", profile)))
            if prefix == "地籍图号：" and font_width(values[prefix], height, "CJK", profile) > end - x and "/" in values[prefix]:
                parts = [part for part in values[prefix].split("/") if part]
                if len(parts) >= 2:
                    mid = (len(parts) + 1) // 2
                    line1 = "/".join(parts[:mid]) + "/"
                    line2 = "/".join(parts[mid:])
                    lines = [line1, line2]
                    row_gap = placeholders["宗地编号："]["insert"][1] - y
                    fits &= max((font_width(line, height, "CJK", profile) for line in lines), default=0) <= end - x
                    fits &= (len(lines) - 1) * height * 1.4 + height <= max(row_gap, height * 2.5) - .4 * unit
                else:
                    lines = [values[prefix]]
                    fits &= font_width(lines[0], height, "CJK", profile) <= end - x
            elif prefix == "权利人：":
                lines = wrap_owner_name(values[prefix], chars)
                fits &= max((font_width(line, height, "CJK", profile) for line in lines), default=0) <= end - x
                row_gap=y-placeholders['地籍图号：']['insert'][1]
                fits &= (len(lines)-1)*height*1.4+height <= row_gap-.8*unit
            else:
                lines = [values[prefix]]
                fits &= max((font_width(line, height, "CJK", profile) for line in lines), default=0) <= end - x
            fields.append((prefix, item, x, y, lines))
        if fits or height <= 1.8 * unit:
            break
        height = max(1.8 * unit, height - .1 * unit)
    report["header_fields"] = []
    for prefix, item, x, y, lines in fields:
        caption = model.doc.entitydb[item["handle"]]
        caption.dxf.height = height
        caption.dxf.style = "CJK"
        caption.set_placement((item["insert"][0], y), align=TextEntityAlignment.LEFT)
        for i, line in enumerate(lines):
            if line:
                model.add_text(line, dxfattribs={"height": height, "style": "CJK", "layer": "NOTE"}).set_placement(
                    (x, y - i * height * 1.4), align=TextEntityAlignment.LEFT)
        report["header_fields"].append({"prefix": prefix, "height_mm": height / unit,
            "style": "CJK", "baseline": y, "value_x": x, "lines": lines})
    if "1:" in placeholders:
        item = placeholders["1:"]
        model.add_text(str(scale), dxfattribs={"height": item["height"], "style": "CJK", "layer": "NOTE"}).set_placement(
            (item["insert"][0] + font_width("1:", item["height"], "CJK", profile) + unit,
             item["insert"][1]), align=TextEntityAlignment.LEFT)
    tb_cfg = (profile.get("drawing") or {}).get("dxf_title_block") or {}
    tb_placeholders = report.get("title_block_placeholders") or {}
    tb_values = {
        "制图者：": str(tb_cfg.get("drawer") or "").strip(),
        "审核者：": str(tb_cfg.get("reviewer") or "").strip(),
        "制图日期：": str(tb_cfg.get("draw_date") or "").strip(),
        "审核日期：": str(tb_cfg.get("review_date") or "").strip(),
    }
    sn_item = tb_placeholders.get("测图说明：")
    clear_empty_sn_placeholder = sn_item is not None and str(sn_item.get("raw_text") or "").strip() == "测图说明："
    if tb_placeholders and (any(tb_values.values()) or "survey_note" in tb_cfg or clear_empty_sn_placeholder):
        report["title_block_fields"] = []
        win_bounds = report["transformed_window_bounds"]
        scale_item = placeholders.get("1:")
        mid_x = (win_bounds[0] + win_bounds[2]) / 2.0
        for prefix, val in tb_values.items():
            if not val or prefix not in tb_placeholders:
                continue
            item = tb_placeholders[prefix]
            caption = model.doc.entitydb[item["handle"]]
            caption.dxf.text = item["label"]
            cap_w = font_width(item["label"], item["height"], item.get("style", "CJK"), profile)
            x = item["insert"][0] + cap_w + 1.0 * unit
            y = item["insert"][1]
            if prefix in ("制图日期：", "审核日期："):
                end = (scale_item["insert"][0] - 2.0 * unit) if scale_item else mid_x
            else:
                end = win_bounds[2] - 1.0 * unit
            h = min(float(item["height"]), 3.0 * unit)
            while h > 1.8 * unit and x + font_width(val, h, "CJK", profile) > end:
                h = max(1.8 * unit, h - 0.1 * unit)
            model.add_text(val, dxfattribs={"height": h, "style": "CJK", "layer": "NOTE"}).set_placement(
                (x, y), align=TextEntityAlignment.LEFT)
            report["title_block_fields"].append({"prefix": prefix, "value": val, "height_mm": h / unit})
        if sn_item is not None and ("survey_note" in tb_cfg or clear_empty_sn_placeholder):
            sn_val = str(tb_cfg.get("survey_note") or "").strip()
            ent = model.doc.entitydb[sn_item["handle"]]
            ent.dxf.text = sn_val
            report["title_block_fields"].append({"prefix": "测图说明：", "value": sn_val, "height_mm": float(sn_item["height"]) / unit})


def neighbor_display_id(feature, profile):
    value = str(field_value(feature, profile, "parcel_id") or "").strip()
    return value if value not in ("国有", "国有土地", "国家", "国家所有") else ""


def audit_placements(placed, obstacles, bounds, clearance, requests):
    from shapely import prepare as _prepare
    from shapely.strtree import STRtree as _STRtree
    from labeling import _bounds_close
    from rust_accel import buffer_cached
    lookup = {request.key: request for request in requests}
    obs_bufs = [buffer_cached(g, clearance, 16) if clearance else g for g in obstacles]
    obs_tree = _STRtree(obs_bufs) if obs_bufs else None
    _prepare(bounds)
    prepared_regions = set()
    result = {"text_obstacle_collisions": 0, "text_text_collisions": 0,
              "text_leader_collisions": 0, "leader_leader_collisions": 0,
              "out_of_frame": 0, "leader_obstacle_collisions": 0, "outside_allowed_region": 0,
              "ambiguous_unleadered_associations": 0,
              "leader_departure_rule": ("explicit circle-cluster fan-out; transverse source-edge crossings only"
                  if any(r.crossing_obstacles for r in requests) else
                  "explicit own obstacle, first anchor-connected intersection only")}
    from point_association import check_joint_association
    joint_checks={}
    groups={r.association_group for r in requests if r.key.startswith('point:') and r.no_leader_distance==0}
    for group in groups:
        peers=[r for r in requests if r.key.startswith('point:') and r.association_group==group]
        anchors={r.key:r.anchor for r in peers}
        centers={p.key:p.center for p in placed if p.key in anchors}
        relaxed={r.key for r in peers if r.no_leader_distance==0 and r.key in centers}
        joint_checks[group]=check_joint_association(centers,anchors,relaxed,clearance,peers[0].peripheral_ring)
    for label in placed:
        if obs_tree is not None:
            result["text_obstacle_collisions"] += int(len(obs_tree.query(label.box, predicate="intersects")) > 0)
        result["out_of_frame"] += int(not bounds.covers(label.box))
        request = lookup[label.key]
        if label.leader is None and request.association_group:
            peers = association_peers(request, requests)
            associated=(joint_checks[request.association_group]['valid'] if request.key.startswith('point:')
                and request.no_leader_distance==0 else near_anchor_association_valid(label.box,request,peers,clearance))
            result["ambiguous_unleadered_associations"] += int(not associated)
        result["leader_obstacle_collisions"] += int(request_leader_obstacle_conflicts(
            label.leader, request, obstacles, clearance))
        if request.allowed_region is not None:
            rid = id(request.allowed_region)
            if rid not in prepared_regions:
                _prepare(request.allowed_region)
                prepared_regions.add(rid)
            result["outside_allowed_region"] += int(not request.allowed_region.covers(label.box))
    c2 = clearance * clearance
    for i, a in enumerate(placed):
        ab = a.box_bounds
        al = a.leader
        alb = a.leader_bounds
        for b in placed[i + 1:]:
            bb = b.box_bounds
            dx = ab[0] - bb[2]
            if bb[0] - ab[2] > dx:
                dx = bb[0] - ab[2]
            if dx < 0.0:
                dx = 0.0
            dy = ab[1] - bb[3]
            if bb[1] - ab[3] > dy:
                dy = bb[1] - ab[3]
            if dy < 0.0:
                dy = 0.0
            if dx * dx + dy * dy <= c2:
                if (not a.rotation and not b.rotation) or a.box.distance(b.box) <= clearance:
                    result["text_text_collisions"] += 1
            bl = b.leader
            if bl is not None and _bounds_close(ab, b.leader_bounds, clearance):
                if a.box.distance(bl) <= clearance:
                    result["text_leader_collisions"] += 1
            if al is not None and _bounds_close(alb, bb, clearance):
                if al.distance(b.box) <= clearance:
                    result["text_leader_collisions"] += 1
            if al is not None and bl is not None and _bounds_close(alb, b.leader_bounds, clearance):
                result["leader_leader_collisions"] += int(leaders_conflict(a, b, clearance))
    return result


def render_dxf(path):
    """Render the actual read-back DXF, not a separately reconstructed plot."""
    from rendering import render_dxf as render_actual_dxf
    render_actual_dxf(path)


def configure_plot_layout(doc, frame, scale, profile, template_report=None):
    """Keep the stated map scale and fit the complete template on the sheet."""
    unit = scale / 1000
    width, height = profile["drawing"]["paper_mm"]
    center = (frame.centroid.x, frame.centroid.y - 2 * unit)
    content_bounds = None
    if template_report:
        from ezdxf import bbox
        extent = bbox.extents(doc.modelspace(), fast=True)
        content_bounds = [extent.extmin.x, extent.extmin.y, extent.extmax.x, extent.extmax.y]
        needed = ((content_bounds[2] - content_bounds[0]) / unit,
                  (content_bounds[3] - content_bounds[1]) / unit)
        choices = [(width, height), (height, width)]
        fitting = [(w, h) for w, h in choices if needed[0] <= w - 10 and needed[1] <= h - 10]
        if not fitting:
            raise ValueError("Complete template does not fit configured paper at the stated scale")
        width, height = fitting[0]
        center = ((content_bounds[0] + content_bounds[2]) / 2,
                  (content_bounds[1] + content_bounds[3]) / 2)
    name = "A4_%d" % scale
    if name in doc.layouts:
        page=doc.layouts.get(name)
        page.delete_all_entities()
    else:
        page = doc.layouts.new(name)
    page.page_setup(size=(width, height), margins=(5, 5, 5, 5), units="mm")
    page.add_viewport(center=(width / 2, height / 2), size=(width - 10, height - 10),
                      view_center_point=center, view_height=(height - 10) * unit)
    doc.layouts.set_active_layout(name)
    for other in list(doc.layouts.names()):
        if other not in ('Model',name):doc.layouts.delete(other)
    if template_report:
        doc.header["$TILEMODE"] = 0
    view_bounds = [center[0] - (width - 10) * unit / 2, center[1] - (height - 10) * unit / 2,
                   center[0] + (width - 10) * unit / 2, center[1] + (height - 10) * unit / 2]
    report = {"layout": name, "paper_mm": [width, height], "scale": scale,
              "model_view_bounds": view_bounds, "content_bounds": content_bounds,
              "complete_template_visible": content_bounds is None or box(*view_bounds).covers(box(*content_bounds))}
    if template_report:
        template_report["plot"] = report
    return report


def write_detail_index(main, details, path, profile, render):
    frames = [shape(item["frame_geojson"]) for item in details]
    scale, frame = map_frame(unary_union([main["geometry"], *frames]), profile)
    unit = scale / 1000
    doc = new_document(profile)
    doc.layers.new("DETAIL_INDEX", dxfattribs={"color": 5, "lineweight": 15})
    model = doc.modelspace()
    write_rings(model, main["geometry"], "PARCEL_BOUNDARY", main["oid"])
    for item, extent in zip(details, frames):
        model.add_lwpolyline(list(extent.exterior.coords)[:-1], close=True, dxfattribs={"layer": "DETAIL_INDEX"})
    obstacles = [main["geometry"].boundary.buffer(0.15 * unit)]
    requests = [LabelRequest(item["detail_id"], item["detail_id"],
                             (extent.centroid.x, extent.centroid.y), 4.2 * unit,
                             font_width(item["detail_id"], 3 * unit, "LATIN", profile),
                             100, max_distance=max(extent.bounds[2] - extent.bounds[0], extent.bounds[3] - extent.bounds[1]) / 2,
                             allowed_region=extent, allow_leader=False)
                for item, extent in zip(details, frames)]
    placed, unplaced = layout_labels(requests, obstacles, frame, 0.4 * unit)
    for label in placed:
        add_text(model, label.text, label.center, 3 * unit, "DETAIL_INDEX", "LATIN")
    x0, y0, x1, y1 = frame.bounds
    model.add_lwpolyline(list(frame.exterior.coords)[:-1], close=True, dxfattribs={"layer": "FRAME"})
    add_text(model, "密集界址点详图索引（同坐标）", ((x0 + x1) / 2, y1 + 6 * unit), 4 * unit)
    add_text(model, "蓝框为详图覆盖范围；源边界和点号不变", ((x0 + x1) / 2, y0 - 6 * unit), 2.3 * unit)
    doc.saveas(str(path))
    verify_geometry(ezdxf.readfile(str(path)), [main])
    if render:
        render_dxf(path)
    return {"path": str(path.resolve()), "unplaced_index_labels": unplaced}


def neighbor_context(features, main, frame, unit, profile):
    neighbors = [{**f, "owner_key": str(field_value(f, profile, "owner_id") or "source_oid:%s" % f["oid"]).strip()}
                 for f in features if f is not main and f['geometry'].intersects(frame)]
    drawing = profile["drawing"]
    context = build_neighbor_context(main["geometry"], neighbors, frame, drawing["neighbor_band_mm"] * unit,
                                  drawing["adjacency_tolerance_m"],
                                  suppress_same_owner=drawing["suppress_same_owner_dividers"],
                                  schematic_extensions=drawing["schematic_extensions"])
    if profile['controls'].get('require_junction_points'):
        context['junctions'] = complete_junctions(main['geometry'],context,drawing['adjacency_tolerance_m'])
    return context


def serializable_context(context):
    return {key: [{k: mapping(v) if hasattr(v, "geom_type") else v for k, v in item.items()}
                  for item in values] for key, values in context.items()}


def owner_contact_lines(region, context, part, ring):
    """Use THIS neighbor's observed contact, never the whole containing hole."""
    if region.get('contact_geometry_override') is not None:
        return line_parts(region['contact_geometry_override'])
    if region.get("oid") is None:
        contact = region.get("contact_geometry")
        return line_parts(contact) if contact is not None else []
    return [line for contact in context["contacts"]
            if contact["oid"] == region["oid"] and contact["part"] == part and contact["ring"] == ring
            and contact.get("confirmed") and contact["relation"] in ("shared_edge", "inside_hole")
            for line in line_parts(contact["contact_geometry"])]


def owner_separator_departures(anchor, context_lines, context_sources):
    """Only branches incident to this observed contact may be left initially."""
    return tuple(i + 1 for i, line in enumerate(context_lines)
                 if line.distance(anchor) <= 1e-8 or
                 (context_sources[i] is not None and
                  Point(context_sources[i]["anchor"]).distance(anchor) <= .001))


def choose_owner_anchor(candidates, preferred, points, contacts, circles, radius, clearance, used_names,
                        circle_blockers, direction=None, radii=None):
    """Attach to a specific observed point circle when circles cover the contact."""
    import numpy as np
    free = unary_union(contacts).difference(circle_blockers)
    pieces = sorted(line_parts(free), key=lambda line: line.length, reverse=True)[:16]
    if pieces:
        candidates = [line.interpolate(fraction, normalized=True) for line in pieces
                      for fraction in ((.05, .25, .5, .75, .95) if direction else (.25, .5, .75))]
    n_pts = len(points)
    if n_pts > 0:
        pts_xy = np.asarray([p['xy'][:2] for p in points], dtype=np.float64)
        pts_r = np.asarray([(radii or {}).get(p['name'], radius) for p in points], dtype=np.float64)
        c_xy = np.asarray([(float(p.x), float(p.y)) for p in candidates], dtype=np.float64)
        c_gaps = (np.hypot(c_xy[:, 0:1] - pts_xy[None, :, 0], c_xy[:, 1:2] - pts_xy[None, :, 1]) - pts_r[None, :]).min(axis=1)
    else:
        pts_xy = np.empty((0, 2), dtype=np.float64)
        pts_r = np.empty(0, dtype=np.float64)
        c_gaps = np.full(len(candidates), radius + clearance + 1.0, dtype=np.float64)
    px_pref, py_pref = float(preferred.x), float(preferred.y)
    cap_g = 2.0 * radius + clearance
    best_i = 0
    best_score = -1e30
    for i, p in enumerate(candidates):
        g = float(c_gaps[i])
        if direction:
            axis = p.x if direction == 'east' else (-p.x if direction == 'west' else (p.y if direction == 'north' else -p.y))
            sc = axis + 0.1 * min(g, cap_g)
        else:
            sc = g - 0.02 * math.hypot(p.x - px_pref, p.y - py_pref)
        if sc > best_score:
            best_score = sc
            best_i = i
    anchor = candidates[best_i]
    if float(c_gaps[best_i]) <= clearance and n_pts > 0:
        supported = []
        for idx_p, p in enumerate(points):
            if p["name"] in used_names:
                continue
            pt = Point(p["xy"])
            if not any(line.distance(pt) <= .001 for line in contacts):
                continue
            if n_pts == 1:
                g_excl = radius + clearance + 1.0
            else:
                ds = np.hypot(pts_xy[:, 0] - pts_xy[idx_p, 0], pts_xy[:, 1] - pts_xy[idx_p, 1]) - pts_r
                ds[idx_p] = 1e30
                g_excl = float(ds.min())
            if g_excl > clearance:
                sc_s = g_excl - 0.02 * math.hypot(pts_xy[idx_p, 0] - px_pref, pts_xy[idx_p, 1] - py_pref)
                supported.append((sc_s, p, pt))
        if supported:
            _, best_p, best_pt = max(supported, key=lambda x: x[0])
            return best_pt, (circles[best_p["name"]],), best_p["name"]
    return anchor, (), None


def fit_target_owner(request, spec, owner, geometry, obstacles, bounds, unit, profile,
                     context_lines=(), context_sources=()):
    """Keep the complete name inside first; use the authorized exterior callout last."""
    drawing = profile['drawing']
    clearance = drawing['clearance_mm'] * unit
    from labeling import LayoutContext
    obstacle_context = LayoutContext(obstacles, clearance)
    choices = [spec['lines']]
    for width in range(18, 3, -1):
        lines = wrap_owner_name(owner, width)
        if len(lines) <= 4 and lines not in choices:
            choices.append(lines)
    if [owner] not in choices:
        choices.append([owner])
    choices = choices[:1] + sorted(choices[1:], key=lambda lines: (
        0 if len(lines) == 3 else 1 if len(lines) == 4 else 2, len(lines)))
    readable_heights = tuple(dict.fromkeys((spec['height'], max(1.8 * unit, .85 * spec['height']))))
    fallback_heights = (drawing['minimum_text_mm'] * unit,)
    component = geometry if geometry.geom_type == 'Polygon' else max(geometry.geoms, key=lambda p: p.area)
    rectangle = list(component.minimum_rotated_rectangle.exterior.coords)
    a, b = max(zip(rectangle, rectangle[1:]), key=lambda pair: math.dist(*pair))
    angle = (math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) + 90) % 180 - 90
    attempts = []

    def try_variant(lines, height, rotation=0, preferred_only=False, **overrides):
        candidate_request = replace(request, text='\n'.join(lines), rotation=rotation,
            preferred_only=preferred_only,
            height=height * (1.5 * len(lines) + .2),
            width=max(font_width(line, height, 'CJK', profile) for line in lines), **overrides)
        found, _ = layout_labels([candidate_request], obstacles, bounds, clearance, search_rounds=1,
                                 obstacle_context=obstacle_context)
        attempts.append({'lines': len(lines), 'text_height_mm': height / unit, 'rotation': rotation,
                         'outside_callout': bool(overrides.get('allow_leader')), 'placed': bool(found)})
        if found and preferred_only and not any(math.dist(found[0].center,xy)<1e-7 for xy in candidate_request.preferred_centers):
            found=[]
        if found:
            return replace(candidate_request, preferred_centers=(found[0].center,)), {
                'lines': lines, 'height': height,
                'owner_placement': 'outside_callout' if overrides.get('allow_leader') else
                                   'rotated_inside' if rotation else 'inside',
                'target_owner_attempts': attempts}
        return None

    for height in readable_heights:
        for lines in choices:
            result = try_variant(lines, height)
            if result:
                return result
    angle = max(-drawing.get('owner_max_rotation_deg', 90), min(drawing.get('owner_max_rotation_deg', 90), angle))
    if abs(angle) > .1:
        for height in readable_heights:
            for lines in choices:
                result = try_variant(lines, height, angle)
                if result:
                    return result
    shells = unary_union([Polygon(part.exterior) for part in
                          ([geometry] if geometry.geom_type == 'Polygon' else geometry.geoms)])
    exterior = bounds.difference(shells.buffer(8*unit))
    bays=[p for p in getattr(exterior.intersection(component.convex_hull),'geoms',()) if p.geom_type=='Polygon']
    bay=exterior.intersection(component.convex_hull)
    if bay.geom_type=='Polygon' and not bay.is_empty:bays=[bay]
    bay_centers=tuple(tuple(polylabel(p,tolerance=.2*unit).coords[0]) for p in sorted(bays,key=lambda p:p.area,reverse=True)[:3])
    # Side-offset centers perpendicular to long axis at ribbon middle (helps straight strips like 035).
    mid_xy = (component.centroid.x, component.centroid.y)
    if not component.contains(Point(mid_xy)):
        rp = component.representative_point()
        mid_xy = (rp.x, rp.y)
    ax_rad = math.radians(angle)
    perp_dirs = [(-math.sin(ax_rad), math.cos(ax_rad)), (math.sin(ax_rad), -math.cos(ax_rad)),
                 (1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)]
    side_centers = []
    for px, py in perp_dirs:
        for dist_mm in (10, 14, 18, 22):
            cx_cand = mid_xy[0] + px * dist_mm * unit
            cy_cand = mid_xy[1] + py * dist_mm * unit
            if exterior.covers(Point(cx_cand, cy_cand)):
                side_centers.append((cx_cand, cy_cand))
    side_centers = tuple(side_centers[:12])
    # A main-owner callout starts at a reliable point strictly inside the parcel.
    blocked=unary_union(obstacles[1:]).buffer(clearance)
    safe=component.difference(blocked)
    def pieces(area):
        if area.geom_type=='Polygon' and not area.is_empty:return [area]
        return [p for p in getattr(area,'geoms',()) if p.geom_type=='Polygon' and not p.is_empty]
    areas=sorted(pieces(safe),key=lambda p:p.area,reverse=True)[:3]
    free=LineString(component.exterior.coords).difference(blocked)
    exits=[line.interpolate(fraction,normalized=True)
           for line in sorted(line_parts(free),key=lambda item:item.length,reverse=True)[:4]
           for fraction in (.5,.25,.75)]
    for exit_point in exits:
        local=pieces(safe.intersection(exit_point.buffer(5*unit)))
        if local:areas.append(max(local,key=lambda p:p.area))
    anchors=[]
    for area in areas:
        point=polylabel(area,tolerance=.05*unit)
        if component.contains(point) and component.boundary.distance(point)>1e-7 and not any(point.distance(p)<1e-7 for p in anchors):
            anchors.append(point)
    for height in readable_heights:
        for strict_bay in ((True,False) if bay_centers else (False,)):
            for lines in choices:
                for anchor in anchors[:12]:
                    text_width=max(font_width(line,height,'CJK',profile) for line in lines)
                    text_height=height*(1.5*len(lines)+.2)
                    balanced=[]
                    for x,y in bay_centers:
                        nearest=nearest_points(shells,Point(x,y))[0]
                        dx,dy=x-nearest.x,y-nearest.y
                        length=math.hypot(dx,dy)
                        if length:
                            for fraction in (.25,.125):
                                shift=max(-text_width*fraction,min(text_width*fraction,component.centroid.x-x))
                                extra=text_height/2+8*unit
                                balanced.append((x+shift+dx/length*extra,y+dy/length*extra))
                    pref_all = (tuple(balanced) if strict_bay else tuple(balanced)+bay_centers+side_centers)
                    result=try_variant(lines,height,anchor=(anchor.x,anchor.y),allowed_region=exterior,
                        preferred_only=strict_bay,
                        preferred_centers=pref_all,
                        allow_leader=True,no_leader_distance=0,peripheral_ring=component.exterior,
                        own_obstacles=(),departure_zone=geometry,crossing_obstacles=(0,),
                        crossing_geometry=geometry.boundary,crossing_limit=4*unit)
                    if result:return result
    # Last resort only: try minimum text height inside before giving up.
    for height in fallback_heights:
        for lines in choices:
            result = try_variant(lines, height)
            if result:
                return result
        if abs(angle) > .1:
            for lines in choices:
                result = try_variant(lines, height, angle)
                if result:
                    return result
    return request, {'owner_placement': 'unplaced', 'target_owner_attempts': attempts}


def point_angles(point, geometry, ring_cache=None):
    from arc_length import ArcLengthIndex
    parts = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    part = parts[point.get("part", 0)]
    ring_index = point.get("ring", 0)
    ring = part.exterior if ring_index == 0 else part.interiors[ring_index - 1]
    cache = ring_cache if ring_cache is not None else {}
    key = (point.get('part', 0), ring_index)
    if key not in cache:
        line = LineString(ring.coords)
        cache[key] = line, ArcLengthIndex(line.coords)
    line, arc = cache[key]
    distance = arc.vertex_stations.get(tuple(point['xy']))
    if distance is None:
        distance = line.project(Point(point['xy']))
    step = min(0.5, line.length / 1000)
    a, b = arc.interpolate([(distance - step) % line.length, (distance + step) % line.length])
    # Outside of the parcel is left for a CW shell and a CCW hole.
    left = (ring_index == 0 and not ring.is_ccw) or (ring_index > 0 and ring.is_ccw)
    nx, ny = (a[1] - b[1], b[0] - a[0]) if left else (b[1] - a[1], a[0] - b[0])
    angle = math.degrees(math.atan2(ny, nx))
    return tuple(dict.fromkeys([angle + offset for offset in
        (0, 15, -15, 30, -30, 45, -45, 60, -60, 75, -75, 90, -90, 105, -105, 120, -120, 135, -135, 150, -150, 165, -165, 180)]
        + [0, 45, 90, 135, 180, 225, 270, 315]))


def request_signature(request):
    value = {"key": request.key, "text": request.text, "anchor": request.anchor,
             "height": request.height, "width": request.width,
             'position_step':request.position_step,'critical':request.critical,'leader_style':request.leader_style,
             "allowed_region": mapping(request.allowed_region) if request.allowed_region is not None else None,
             'association_geometry': mapping(request.association_geometry) if request.association_geometry is not None else None}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def apply_pal_seeds(requests, pal_file):
    if pal_file is None:
        return requests, 0
    result = json.loads(Path(pal_file).read_text(encoding="utf-8"))
    lookup = {item["key"]: item for item in result["native_placed"]}
    seeded, count = [], 0
    for request in requests:
        request = replace(request, preferred_centers=())
        item = lookup.get(request.key)
        if item and item.get("request_signature") == request_signature(request):
            request = replace(request, preferred_centers=(tuple(item["center"]),))
            count += 1
        seeded.append(request)
    return seeded, count


def export_layout_input(path, requests, obstacles, frame, scale, clearance, specs, profile):
    from rust_accel import mapping_cached
    font_names = {
        "LATIN": drawing_font(profile["drawing"]["latin_font"]).getname()[0],
        "CJK": drawing_font(profile["drawing"]["cjk_font"]).getname()[0],
    }
    payload = {"requests": [], "obstacles": [mapping_cached(item) for item in obstacles],
               "bounds": mapping_cached(frame), "scale": scale, "clearance": clearance}
    for request in requests:
        item = {key: getattr(request, key) for key in
                ("key", "text", "anchor", "height", "width", "priority", "max_distance", "rotation",
                 "own_obstacles", "allow_leader", "required", "no_leader_distance", "association_group",
                 'departure_obstacles', 'crossing_obstacles', 'crossing_limit', 'routing_ports',
                 'position_step', 'critical', 'leader_style','preferred_angles','preferred_centers','preferred_only')}
        item["allowed_region"] = mapping_cached(request.allowed_region)
        item['association_geometry'] = mapping_cached(request.association_geometry)
        item['peripheral_ring'] = mapping_cached(request.peripheral_ring)
        item['departure_zone'] = mapping_cached(request.departure_zone)
        item['crossing_geometry'] = mapping_cached(request.crossing_geometry)
        item["font_height"] = specs[request.key]["height"]
        item['ordinary_font_exception']=bool(specs[request.key].get('ordinary_font_exception'))
        item.update({key: specs[request.key].get(key) for key in
                     ('display_direction', 'owner_placement', 'part', 'ring')})
        item["font_family"] = font_names.get(specs[request.key]["style"], font_names["CJK"])
        item["request_signature"] = request_signature(request)
        payload["requests"].append(item)
    payload["input_signature"] = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    # Transient replay data: compact JSON uses the C encoder and retains all fields.
    Path(path).write_text(json.dumps(payload,ensure_ascii=False,separators=(',',':')),encoding='utf-8')


def place_owner_alternatives(requests, placed, unplaced, obstacles, bounds, clearance, anchor_options):
    """Try other observed contact anchors, keeping already placed labels fixed."""
    requests, placed, unplaced = list(requests), list(placed), list(unplaced)
    changes = []
    if not anchor_options:
        return requests, placed, unplaced, changes
    from labeling import LayoutContext
    base_ctx = LayoutContext(obstacles, clearance)
    for failure in list(unplaced):
        key = failure["key"]
        if not key.startswith("owner:"):
            continue
        options = anchor_options.get(key, ())[:16]
        if not options:
            continue
        index = next(i for i, request in enumerate(requests) if request.key == key)
        request = requests[index]
        extra = [label.box for label in placed] + [label.leader for label in placed if label.leader is not None]
        fixed = list(obstacles) + extra
        ctx = base_ctx.extend(extra)
        for attempt, option in enumerate(options, 1):
            if math.dist(option["anchor"], request.anchor) < 1e-7 and not option.get("preferred_centers"):
                continue
            alternative = replace(request, anchor=option["anchor"], own_obstacles=option["own_obstacles"],
                                  no_leader_distance=0, preferred_centers=tuple(option.get("preferred_centers", ())))
            candidate, missing = layout_labels([alternative], fixed, bounds, clearance, search_rounds=1,
                                              association_context=requests, obstacle_context=ctx)
            if missing:
                continue
            proposed = list(requests)
            proposed[index] = alternative
            audit = audit_placements(placed + candidate, obstacles, bounds, clearance, proposed)
            if any(value for value in audit.values() if isinstance(value, (int, float))):
                continue
            requests = proposed
            placed += candidate
            unplaced = [item for item in unplaced if item["key"] != key]
            changes.append({"key": key, "previous_anchor": request.anchor, "anchor": alternative.anchor,
                            "owner_anchor_point": option.get("owner_anchor_point"), "attempts": attempt})
            break
    return requests, placed, unplaced, changes


def paired_owner_candidates(request, contacts, circle_blockers, obstacles, context_lines, context_sources, unit):
    """Pair feasible text envelopes with their nearest observed contact point.

    The bounded grid proposes positions only. Every resulting pair still goes
    through the ordinary source-boundary, circle, leader and label checks.
    """
    if not contacts or request.allowed_region is None:
        return []
    free = unary_union(contacts).difference(circle_blockers)
    if free.is_empty:
        return []
    region = request.allowed_region.intersection(free.envelope.buffer(request.max_distance))
    if region.is_empty:
        return []
    x0, y0, x1, y1 = region.bounds
    prepared = prep(region)
    # Source boundary, every circle and template protection stay immutable.
    hard = prep(unary_union([obstacles[0], *obstacles[len(context_lines) + 1:]]))
    step = max(min(request.width, request.height) / 4, request.max_distance / 50,
               math.sqrt(max(0, (x1 - x0) * (y1 - y0)) / 12000), unit)
    columns, rows = math.ceil((x1 - x0) / step) + 1, math.ceil((y1 - y0) / step) + 1
    while columns * rows > 12000:
        step *= max(1.01, math.sqrt(columns * rows / 12000))
        columns, rows = math.ceil((x1 - x0) / step) + 1, math.ceil((y1 - y0) / step) + 1
    pairs = []
    for row in range(rows):
        y = y0 + row * step
        for column in range(columns):
            x = x0 + column * step
            rectangle = box(x - request.width / 2, y - request.height / 2,
                            x + request.width / 2, y + request.height / 2)
            if not prepared.covers(rectangle) or hard.intersects(rectangle):
                continue
            anchor = nearest_points(free, rectangle)[0]
            distance = anchor.distance(Point(x, y))
            if distance > request.max_distance:
                continue
            pairs.append((distance, (x, y), anchor))
    chosen = []
    for distance, center, anchor in sorted(pairs, key=lambda item: (item[0], item[1])):
        if any(math.dist(center, item["preferred_centers"][0]) < min(request.width, request.height) / 2
               for item in chosen):
            continue
        chosen.append({"anchor": (anchor.x, anchor.y), "preferred_centers": (center,),
                       "own_obstacles": (0, *owner_separator_departures(anchor, context_lines, context_sources))})
        if len(chosen) == 12:
            break
    return chosen


def shrink_point_labels(requests, specs, placed, unplaced, obstacles, bounds, unit, profile):
    """Keep J text local and unled; shrink crowded points before omitting any."""
    requests = list(requests)
    changes = []
    drawing = profile['drawing']
    from labeling import LayoutContext
    obstacle_context=LayoutContext(obstacles,drawing['clearance_mm']*unit)
    minimum = drawing['minimum_point_text_mm']
    if drawing.get('uniform_J_font'):
        if drawing.get('owner_group_radius_mm', 0) > 0:
            non_periph_keys = {r.key for r in requests if r.key.startswith('point:') or not specs[r.key].get('peripheral')}
        else:
            non_periph_keys = {r.key for r in requests}
        periph_placed = [p for p in placed if p.key not in non_periph_keys]
        periph_unplaced = [f for f in unplaced if f['key'] not in non_periph_keys]
        best = (list(requests), [p for p in placed if p.key in non_periph_keys],
                [f for f in unplaced if f['key'] in non_periph_keys], {})
        def score(missing):
            keys = {r['key'] for r in missing}
            return (sum(r.critical and r.key in keys for r in requests),
                    sum(k.startswith('owner:') for k in keys), sum(k.startswith('point:') for k in keys))
        for size in dict.fromkeys((drawing['point_text_mm'], max(minimum,1.8), minimum)):
            height = size * unit
            trial = [point_request_at_font(r,height,profile)
                     if r.key.startswith('point:') else r for r in requests]
            sub_trial = [r for r in trial if r.key in non_periph_keys]
            labels, missing = layout_labels(sub_trial, obstacles, bounds, drawing['clearance_mm']*unit,
                candidate_limit=256, improve_budget=250,obstacle_context=obstacle_context)
            if score(missing) < score(best[2]) or score(missing) == score(best[2]) and not best[3]:
                best = (trial, labels, missing, {r.key:height for r in trial if r.key.startswith('point:')})
            changes.append({'font_mm':size,'policy':'position_search_before_parcel_wide_font_change',
                'remaining':[p['key'] for p in missing if p['key'].startswith('point:')]})
            if not any(p['key'].startswith('point:') for p in missing):
                break
        for key,height in best[3].items():
            specs[key]['height'] = height
        return best[0], periph_placed + best[1], periph_unplaced + best[2], changes
    for size in dict.fromkeys((2.0, 1.6, 1.2, minimum)):
        size = max(size, minimum)
        failed = {item['key'] for item in unplaced if item['key'].startswith('point:')}
        if not failed:
            break
        crowded = [r for r in requests if r.key in failed]
        changed = []
        for index, request in enumerate(requests):
            spec = specs[request.key]
            if not request.key.startswith('point:') or spec['height'] <= size * unit + 1e-8:
                continue
            if not any(request.association_group == other.association_group and
                       math.dist(request.anchor, other.anchor) <= 2 * drawing['max_point_label_offset_mm'] * unit
                       for other in crowded):
                continue
            height = size * unit
            requests[index] = replace(point_request_at_font(request,height,profile),allow_leader=False)
            spec['height'] = height
            changed.append(request.key)
        if changed:
            placed, unplaced = layout_labels(requests, obstacles, bounds, drawing['clearance_mm'] * unit,
                candidate_limit=128, improve_budget=80,obstacle_context=obstacle_context)
            changes.append({'font_mm': size, 'keys': changed,
                            'remaining': [p['key'] for p in unplaced if p['key'].startswith('point:')]})
    return requests, placed, unplaced, changes


def recover_point_labels(requests, placed, unplaced, obstacles, branches, geometry, bounds, clearance, unit,
                         owner_groups=None, specs=None, profile=None):
    """Retry a dense external grid; the original ring/region constraints remain."""
    missing={f['key'] for f in unplaced if f['key'].startswith('point:')}
    if not missing:return requests,placed,unplaced,[]
    if geometry is not None and not geometry.is_empty and float(geometry.length) > 10000.0:
        pt_reqs = [r for r in requests if r.key.startswith('point:')]
        if len(pt_reqs) > 120 and not any(r.critical and r.key in missing for r in pt_reqs):
            return requests, placed, unplaced, []
    from labeling import LayoutContext
    base=list(obstacles)+list(branches)
    base_context=LayoutContext(base,clearance)
    changed=[];trials=[]
    for request in requests:
        if request.key not in missing:
            trials.append(request);continue
        if profile is not None:
            # User confirmed 2026-10-23: at most 8 mm, always outside THIS ring.
            point={'xy':request.anchor}
            if request.association_group and request.association_group.startswith('boundary_points:'):
                point['part'],point['ring']=map(int,request.association_group.split(':')[-2:])
            maximum=8*unit
            region=point_allowed_region(point,geometry,bounds,maximum+math.hypot(request.width,request.height)/2)
            request=replace(request,max_distance=maximum,no_leader_distance=maximum,allowed_region=region)
        step=.35*unit
        count=math.ceil(request.max_distance/step)
        centers=[(request.anchor[0]+x*step,request.anchor[1]+y*step)
                 for x in range(-count,count+1) for y in range(-count,count+1)
                 if math.hypot(x*step,y*step)<=request.max_distance]
        centers.sort(key=lambda xy:(math.dist(xy,request.anchor),xy))
        trials.append(replace(request,preferred_centers=tuple(request.preferred_centers)+tuple(centers)))
    extra=[p.box for p in placed]+[p.leader for p in placed if p.leader is not None]
    fixed=base+extra
    additions,failed=layout_labels([r for r in trials if r.key in missing],fixed,bounds,clearance,
        candidate_limit=512,improve_budget=400,association_context=trials,obstacle_context=base_context.extend(extra))
    placed=list(placed)+additions
    unplaced=[f for f in unplaced if f['key'] not in missing]+failed
    from labeling import _candidates,association_peers
    failed_keys={f['key'] for f in failed}
    viable=[r for r in trials if r.key in failed_keys and next(_candidates(r,base_context.tree,
        base_context.buffered,bounds,clearance,association_peers(r,trials),obstacle_context=base_context,candidate_limit=1),None) is not None]
    if viable:
        movable={g['key'] for g in (owner_groups or {}).get('groups',[]) if g['unled_clear'] and len(g['members'])==1}
        movable={r.key for r in trials if r.key in movable and not r.allow_leader}
        local={r.key for r in trials if any(math.dist(r.anchor,target.anchor)<=
            r.max_distance+target.max_distance+math.hypot(r.width,r.height)+math.hypot(target.width,target.height)
            for target in viable)}
        # A jointly verified label has one accepted center. An ordinary retry
        # cannot move it independently of the other members of that proof.
        local-={r.key for r in trials if r.key.startswith('point:') and r.no_leader_distance==0}
        movable &= local
        accepted={p.key:p for p in placed if (p.key.startswith('point:') and p.key in local) or p.key in movable}
        fixed_labels=[p for p in placed if p.key not in accepted]
        trials=[replace(r,preferred_centers=(accepted[r.key].center,)+tuple(r.preferred_centers))
                if r.key in accepted else r for r in trials]
        extra=[p.box for p in fixed_labels]+[p.leader for p in fixed_labels if p.leader is not None]
        fixed=base+extra
        variable=[replace(r,priority=max(120,r.priority)) if r.key.startswith('point:') and not r.critical else r
                  for r in trials if r.key in local and (r.key.startswith('point:') or r.key in movable)]
        repacked,remaining=layout_labels(variable,fixed,bounds,clearance,
            search_rounds=1,candidate_limit=512,improve_budget=800,association_context=trials,
            initial_placements=list(accepted.values()),obstacle_context=base_context.extend(extra))
        variable_keys={r.key for r in variable}
        local_failed={f['key'] for f in failed if f['key'] in variable_keys}
        if {p.key for p in repacked}.issuperset(accepted) and len(remaining)<len(local_failed):
            additions=[p for p in repacked if p.key in missing]
            placed=fixed_labels+repacked
            unplaced=[f for f in unplaced if f['key'] not in variable_keys]+remaining
    changed=[{'key':p.key,'policy':'same_source_ring_external_grid_retry',
              'center_distance_mm':math.dist(p.center,next(r.anchor for r in trials if r.key==p.key))/unit}
             for p in additions]
    pending={failure['key'] for failure in unplaced}
    if specs is not None and profile is not None and not any(r.critical and r.key in pending for r in trials):
        ordinary=[r for r in trials if r.key.startswith('point:') and not r.critical]
        budget=max(1,math.ceil(len(ordinary)*.1))
        used=sum(bool(specs[r.key].get('ordinary_font_exception')) for r in ordinary)
        failed={f['key'] for f in unplaced}
        for index,request in enumerate(trials):
            if used>=budget:break
            if request.key not in failed or request.critical or not request.key.startswith('point:'):continue
            context=None
            for size in (1.8,1.6,1.4,1.2,1.0):
                if size*unit>=specs[request.key]['height']-1e-8:continue
                candidate=point_request_at_font(request,size*unit,profile)
                if next(_candidates(candidate,base_context.tree,base_context.buffered,bounds,clearance,
                        association_peers(candidate,trials),obstacle_context=base_context,candidate_limit=1),None) is None:continue
                if context is None:
                    extra=[p.box for p in placed]+[p.leader for p in placed if p.leader is not None]
                    fixed=base+extra
                    context=base_context.extend(extra)
                options,missing=layout_labels([candidate],fixed,bounds,clearance,search_rounds=1,
                    candidate_limit=128,association_context=trials,obstacle_context=context)
                if missing:continue
                previous=specs[request.key]['height']/unit
                specs[request.key].update(height=size*unit,ordinary_font_exception=True)
                trials[index]=candidate;placed+=options
                unplaced=[f for f in unplaced if f['key']!=request.key]
                changed.append({'key':request.key,'policy':'user_authorized_rare_ordinary_J_font_exception',
                    'before_font_mm':previous,'font_mm':size,'center_distance_mm':math.dist(options[0].center,request.anchor)/unit,
                    'external_ring_only':True,'association_checked':True})
                used+=1
                break
    return trials,placed,unplaced,changed


def restore_unled_owner_sizes(requests, specs, placed, obstacles, branches, bounds, unit, profile, groups):
    """Retry movement and wrapping at normal size after the final scene exists."""
    eligible={g['key'] for g in (groups or {}).get('groups',[]) if g['unled_clear'] and len(g['members'])==1}
    requests,placed=list(requests),list(placed);changes=[]
    target=profile['drawing']['owner_text_mm']*unit
    clearance=profile['drawing']['clearance_mm']*unit
    for key in sorted(eligible):
        if specs[key]['height']>=target-1e-8:continue
        ri=next(i for i,r in enumerate(requests) if r.key==key)
        pi=next(i for i,p in enumerate(placed) if p.key==key)
        original=requests[ri];label=placed[pi]
        fixed=list(obstacles)+list(branches)+[p.box for p in placed if p.key!=key]
        fixed += [p.leader for p in placed if p.key!=key and p.leader is not None]
        name=''.join(specs[key]['lines'])
        options=[specs[key]['lines']]
        for chars in (12,8,6):
            lines=wrap_owner_name(name,chars)
            if lines not in options:options.append(lines)
        for lines in options:
            alternative=replace(original,text='\n'.join(lines),height=target*(1.5*len(lines)+.2),
                width=max(font_width(line,target,'CJK',profile) for line in lines),allow_leader=False,
                preferred_centers=(label.center,)+tuple(original.preferred_centers))
            found,missing=layout_labels([alternative],fixed,bounds,clearance,search_rounds=1,
                candidate_limit=64,association_context=requests)
            if not missing:
                changes.append({'key':key,'before_font_mm':specs[key]['height']/unit,
                    'font_mm':target/unit,'center_unchanged':math.dist(found[0].center,label.center)<1e-7})
                requests[ri],placed[pi]=alternative,found[0]
                specs[key].update(lines=lines,height=target)
                break
    return requests,placed,changes


def restore_single_owner_sizes(requests,specs,placed,obstacles,geometry,points,circles,bounds,unit,profile,groups,features):
    """Retry normal names and their real guidance after the final J scene."""
    requests=list(requests);placed=list(placed);changes=[]
    if not groups:return requests,placed,[],changes
    normal=profile['drawing']['owner_text_mm']*unit
    normal_profile={**profile,'drawing':{**profile['drawing'],
        'minimum_text_mm':profile['drawing']['owner_text_mm']}}
    for index,group in enumerate(groups['groups']):
        key=group['key']
        if len(group['members'])!=1 or specs[key]['height']>=normal-1e-8:continue
        other_edges=[LineString(edge) for g in groups['groups'] if g is not group for edge in g['edges']]
        local_specs={k:{**value,'peripheral':k==key} for k,value in specs.items()}
        updated,labels,failed,report,new_edges=consolidate_owner_labels(requests,local_specs,placed,[],
            list(obstacles)+other_edges,geometry,points,circles,bounds,unit,normal_profile,
            lambda text,height:font_width(text,height,'CJK',profile),features,candidate_limit=8)
        if report['targets_covered']!=1 or not report['groups'] or local_specs[key]['height']<normal-1e-8:continue
        before=specs[key]['height']/unit
        restored=local_specs[key]
        restored['peripheral']=specs[key]['peripheral']
        specs[key].update(restored)
        requests=updated;placed=labels
        groups['groups'][index]=report['groups'][0]
        for target in report['targets']:
            slot=next((i for i,t in enumerate(groups['targets']) if t['key']==target['key']),None)
            if slot is not None:groups['targets'][slot]=target
        changes.append({'key':key,'before_font_mm':before,'font_mm':normal/unit,
            'method':'normal_size_and_guidance_retried_after_final_J','J_positions_preserved':True})
    branches=[LineString(edge) for group in groups['groups'] for edge in group['edges']]
    return requests,placed,branches,changes


def retry_junction_labels(requests,specs,placed,unplaced,obstacles,branches,bounds,unit,profile):
    """User-approved rare small-font exceptions for mandatory junction J only."""
    if not profile['drawing'].get('allow_junction_font_exceptions'):
        return requests,placed,unplaced,[]
    requests=list(requests)
    critical={r.key for r in requests if r.critical and r.key.startswith('point:')}
    if not any(f['key'] in critical for f in unplaced):
        return requests,placed,unplaced,[]
    original_heights={r.key:specs[r.key]['height']/unit for r in requests if r.key in critical}
    owners=[p for p in placed if not p.key.startswith('point:')]
    fixed=list(obstacles)+[p.box for p in owners]+list(branches)
    fixed += [p.leader for p in owners if p.leader is not None]
    from labeling import LayoutContext
    fixed_ctx = LayoutContext(fixed, profile['drawing']['clearance_mm']*unit)
    def count(missing):return sum(f['key'] in critical for f in missing)
    minimum=profile['drawing']['junction_minimum_point_text_mm']
    for size in dict.fromkeys(max(value,minimum) for value in (1.4,1.2,1.0,.9,minimum)):
        failed={f['key'] for f in unplaced if f['key'] in critical}
        if not failed: break
        size=max(size,profile['drawing']['junction_minimum_point_text_mm'])
        trial=[point_request_at_font(r,size*unit,profile)
            if r.key in failed and size<specs[r.key]['height']/unit else r for r in requests]
        points=[r for r in trial if r.key.startswith('point:')]
        options,missing=layout_labels(points,fixed,bounds,profile['drawing']['clearance_mm']*unit,
            candidate_limit=384,improve_budget=300,association_context=trial,obstacle_context=fixed_ctx)
        if count(missing)>=count(unplaced): continue
        requests=trial
        placed=owners+options
        unplaced=[f for f in unplaced if not f['key'].startswith('point:')]+missing
        for request in points:
            if request.key in failed:specs[request.key]['height']=min(size*unit,specs[request.key]['height'])
    lookup={p.key:p for p in placed}
    exceptions=[{'key':r.key,'normal_height_mm':original_heights[r.key],
        'font_height_mm':specs[r.key]['height']/unit,'anchor':r.anchor,
        'placed':r.key in lookup,'center_distance_mm':math.dist(lookup[r.key].center,r.anchor)/unit if r.key in lookup else None,
        'reason':'user_approved_rare_mandatory_junction_font_exception','leader':False}
        for r in requests if r.key in critical and specs[r.key]['height']/unit<original_heights[r.key]-1e-7]
    return requests,placed,unplaced,exceptions


def guard_separator_fragments(requests, placed, unplaced, obstacles, context_lines, bounds, unit, clearance):
    """Departure from one visible fragment never exempts a nearby second fragment."""
    requests, placed, unplaced, obstacles = list(requests), list(placed), list(unplaced), list(obstacles)
    start = len(obstacles)
    guards, repairs = [], []
    for index, geometry in enumerate(context_lines, 1):
        parts = line_parts(geometry)
        if len(parts) <= 1:
            continue
        for part in parts:
            guard = part.buffer(SEPARATOR_HALF_MM * unit)
            guard_index = len(obstacles)
            obstacles.append(guard)
            for i, request in enumerate(requests):
                if index in request.own_obstacles and guard.buffer(clearance).covers(Point(request.anchor)):
                    requests[i] = replace(request, own_obstacles=(*request.own_obstacles, guard_index))
            guards.append({'separator_index': index - 1, 'obstacle_index': guard_index,
                           'geometry': mapping(part)})
    for label in list(placed):
        index = next(i for i, r in enumerate(requests) if r.key == label.key)
        request = requests[index]
        if label.leader is None or not request_leader_obstacle_conflicts(label.leader, request, obstacles, clearance):
            continue
        others = [p for p in placed if p.key != label.key]
        fixed = obstacles + [p.box for p in others] + [p.leader for p in others if p.leader is not None]
        found, missing = layout_labels([request], fixed, bounds, clearance,
            candidate_limit=256, association_context=requests)
        placed = others + found
        unplaced = [p for p in unplaced if p['key'] != label.key] + missing
        repairs.append({'key': label.key, 'reason': 'departure_is_local_to_each_visible_separator_fragment',
                        'resolved': not bool(missing)})
    return requests, placed, unplaced, obstacles, {'obstacle_start': start, 'guards': guards, 'repairs': repairs}


def restore_owner_text_size(requests, specs, placed, obstacles, bounds, unit, profile):
    """Enlarge only where the final diagram permits, keeping every text center fixed."""
    requests, placed = list(requests), list(placed)
    clearance = profile['drawing']['clearance_mm'] * unit
    target = profile['drawing']['owner_text_mm'] * unit
    changes = []
    indices = {r.key: i for i, r in enumerate(requests)}
    for index, label in enumerate(placed):
        if not label.key.startswith('owner:'):
            continue
        request = requests[indices[label.key]]
        start_height = specs[label.key]['height']
        height = start_height
        for size in sorted(set((1.4 * unit, 1.6 * unit, 1.8 * unit, 2 * unit, target))):
            if size <= height + 1e-8 or size > target + 1e-8:
                continue
            factor = size / height
            rectangle = scale_geometry(label.box, xfact=factor, yfact=factor, origin=label.center)
            if (not bounds.covers(rectangle) or
                    request.allowed_region is not None and not request.allowed_region.covers(rectangle) or
                    any(rectangle.distance(o) <= clearance for o in obstacles) or
                    any(rectangle.distance(other.box) <= clearance or
                        other.leader is not None and rectangle.distance(other.leader) <= clearance
                        for other in placed if other.key != label.key)):
                break
            if label.leader is None and request.association_group and not near_anchor_association_valid(
                    rectangle, request, association_peers(request, requests), clearance):
                break
            leader = label.leader
            if leader is not None:
                pieces = [line for line in line_parts(leader.difference(rectangle))
                          if line.distance(Point(request.anchor)) < 1e-7]
                if len(pieces) != 1:
                    break
                leader = pieces[0]
                if math.dist(leader.coords[0], request.anchor) > math.dist(leader.coords[-1], request.anchor):
                    leader = LineString(list(leader.coords)[::-1])
            request = replace(request, height=request.height * factor, width=request.width * factor)
            label = replace(label, height=request.height, width=request.width, box=rectangle,
                            leader=leader, leader_tail=None)
            requests[indices[label.key]], placed[index] = request, label
            specs[label.key]['height'] = height = size
        if height > start_height + 1e-8:
            changes.append({'key': label.key, 'reason': 'restore_readable_owner_font',
                'before_font_mm': start_height / unit, 'font_mm': height / unit, 'center_unchanged': True})
    return requests, placed, changes


def retry_owners_after_display_cleanup(requests, specs, placed, unplaced, obstacles, bounds, unit, profile,
                                       retry_missing=True):
    """Keep J positions fixed while fitting complete, readable owner names."""
    requests, placed, unplaced = list(requests), list(placed), list(unplaced)
    changes = []
    for failure in (list(unplaced) if retry_missing else []):
        key = failure['key']
        if not key.startswith('owner:'):
            continue
        index = next(i for i, r in enumerate(requests) if r.key == key)
        request, spec = requests[index], specs[key]
        height = profile['drawing']['minimum_text_mm'] * unit
        options = [spec['lines']]
        full = ''.join(spec['lines'])
        for chars in (12, 8, 6):
            lines = wrap_owner_name(full, chars)
            if len(lines) <= 4 and lines not in options:
                options.append(lines)
        fixed = list(obstacles) + [p.box for p in placed] + [p.leader for p in placed if p.leader is not None]
        solved = False
        for lines in options:
            for angle in (0, 30, -30, 90):
                if abs(angle) > profile['drawing'].get('owner_max_rotation_deg',90):
                    continue
                alternative = replace(request, text='\n'.join(lines), rotation=angle,
                    height=height * (1.5 * len(lines) + .2),
                    width=max(font_width(line, height, 'CJK', profile) for line in lines))
                labels, missing = layout_labels([alternative], fixed, bounds,
                    profile['drawing']['clearance_mm'] * unit, candidate_limit=256, association_context=requests)
                if missing:
                    continue
                proposed = list(requests)
                proposed[index] = alternative
                audit = audit_placements(placed + labels, obstacles, bounds,
                    profile['drawing']['clearance_mm'] * unit, proposed)
                if any(v for v in audit.values() if isinstance(v, (int, float))):
                    continue
                requests = proposed
                placed += labels
                unplaced = [r for r in unplaced if r['key'] != key]
                spec.update(height=height, lines=lines)
                changes.append({'key': key, 'reason': 'space_freed_by_display_cleanup',
                                'font_mm': height / unit, 'rotation': angle})
                solved = True
                break
            if solved:
                break
    missing_owners = sum(r['key'].startswith('owner:') for r in unplaced)
    if missing_owners and retry_missing:
        # A successful large name can fence off several later names. Shrink
        # and reflow the owners together while every J label remains fixed.
        points = [p for p in placed if p.key.startswith('point:')]
        fixed = list(obstacles) + [p.box for p in points]
        fixed += [p.leader for p in points if p.leader is not None]
        for chars in (None, 12, 8, 6):
            alternatives = []
            height = profile['drawing']['minimum_text_mm'] * unit
            for request in requests:
                if not request.key.startswith('owner:'):
                    continue
                lines = request.text.splitlines() if chars is None else wrap_owner_name(
                    ''.join(request.text.splitlines()), chars)
                if len(lines) > 4 and chars is not None:
                    lines = request.text.splitlines()
                alternatives.append(replace(request, text='\n'.join(lines),
                    height=height * (1.5 * len(lines) + .2),
                    width=max(font_width(line, height, 'CJK', profile) for line in lines)))
            found, failures = layout_labels(alternatives, fixed, bounds,
                profile['drawing']['clearance_mm'] * unit, candidate_limit=256,
                improve_budget=150, association_context=requests)
            proposed = [r for r in requests if r.key.startswith('point:')] + alternatives
            audit = audit_placements(points + found, obstacles, bounds,
                profile['drawing']['clearance_mm'] * unit, proposed)
            if len(failures) >= missing_owners or any(v for v in audit.values() if isinstance(v, (int, float))):
                continue
            previous_missing = missing_owners
            requests, placed = proposed, points + found
            unplaced = [r for r in unplaced if r['key'].startswith('point:')] + failures
            missing_owners = len(failures)
            for request in alternatives:
                specs[request.key].update(height=height, lines=request.text.splitlines())
            changes.append({'reason': 'joint_owner_reflow_after_display_cleanup',
                'before_missing': previous_missing, 'after_missing': missing_owners,
                'font_mm': height / unit, 'wrap_chars': chars, 'J_positions_unchanged': True})
            if not missing_owners:
                break
    requests, placed, readability_changes = restore_owner_text_size(
        requests, specs, placed, obstacles, bounds, unit, profile)
    changes += readability_changes
    return requests, placed, unplaced, changes


def main_map_callouts(requests, specs, placed, unplaced, obstacles, bounds, geometry, circles, unit, profile):
    """Village/group callouts only. J numbers never enter this fallback.

    Only an initial connected cluster of source point circles is exempt from
    leader spacing. Outside it, leaders and every text envelope remain separate.
    A leader may cross source edges transversely, but cannot follow an edge.
    """
    requests = list(requests)
    clearance = profile['drawing']['clearance_mm'] * unit
    zones = unary_union([obstacles[index].buffer(clearance * 1.1) for index in circles.values()])
    zones = list(zones.geoms) if hasattr(zones, 'geoms') else [zones]
    zones = [Point((zone.bounds[0] + zone.bounds[2]) / 2, (zone.bounds[1] + zone.bounds[3]) / 2).buffer(
        math.hypot(zone.bounds[2] - zone.bounds[0], zone.bounds[3] - zone.bounds[1]) / 2 + clearance)
        for zone in zones if not zone.is_empty]
    holes = unary_union([Polygon(ring) for part in
        ([geometry] if geometry.geom_type == 'Polygon' else geometry.geoms) for ring in part.interiors])
    diagonal = math.hypot(bounds.bounds[2] - bounds.bounds[0], bounds.bounds[3] - bounds.bounds[1])
    failures = {item['key'] for item in unplaced}
    changed = []
    for index, request in enumerate(requests):
        if not request.key.startswith('owner:') or specs[request.key].get('source_ring') is None:
            continue
        zone = next((item for item in sorted(zones, key=lambda item: item.area) if item.covers(Point(request.anchor))), None)
        if request.key not in failures:
            continue
        spec = specs[request.key]
        source = spec['source_ring']
        allowed = bounds.difference(Polygon(source))
        if spec.get('ring'):
            allowed = allowed.difference(holes)
        else:
            parts = [geometry] if geometry.geom_type == 'Polygon' else geometry.geoms
            allowed = allowed.difference(unary_union([Polygon(p.exterior) for p in parts]))
            direction = spec.get('display_direction')
            if direction:
                sx0, sy0, sx1, sy1 = Polygon(source).bounds
                cx, cy = (sx0 + sx1) / 2, (sy0 + sy1) / 2
                bx0, by0, bx1, by1 = bounds.bounds
                allowed = allowed.intersection({'east': box(cx, by0, bx1, by1),
                    'west': box(bx0, by0, cx, by1), 'north': box(bx0, cy, bx1, by1),
                    'south': box(bx0, by0, bx1, cy)}[direction])
        departure = tuple(i for i in circles.values() if zone is not None and zone.intersects(obstacles[i]))
        requests[index] = replace(request, allowed_region=allowed, max_distance=diagonal,
            allow_leader=True, no_leader_distance=request.no_leader_distance, departure_zone=zone,
            departure_obstacles=departure, crossing_obstacles=(0,), crossing_geometry=geometry.boundary,
            crossing_limit=4 * unit, preferred_centers=())
        changed.append(request.key)
        spec['main_callout'] = True
    if changed:
        groups = {}
        for index, request in enumerate(requests):
            if request.key in changed and request.departure_zone is not None:
                groups.setdefault(id(request.departure_zone), []).append(index)
        for indices in groups.values():
            center = requests[indices[0]].departure_zone.centroid
            ordered = sorted(indices, key=lambda i: (math.atan2(requests[i].anchor[1] - center.y,
                requests[i].anchor[0] - center.x), requests[i].key))
            if len(ordered) < 4:
                continue
            for rank, index in enumerate(ordered):
                angle = -180 + 360 * (rank + .5) / len(ordered)
                request = requests[index]
                radius = (request.departure_zone.bounds[2] - request.departure_zone.bounds[0]) / 2
                ports, centers = [], []
                for offset in (0, -7.5, 7.5, -15, 15, -30, 30):
                    radians = math.radians(angle + offset)
                    vx, vy = math.cos(radians), math.sin(radians)
                    ports.append((center.x + vx * radius, center.y + vy * radius))
                    support = abs(vx) * request.width / 2 + abs(vy) * request.height / 2 + clearance * 2
                    for margin in (0, 3 * unit, 6 * unit, 12 * unit):
                        centers.append((center.x + vx * (radius + support + margin),
                                        center.y + vy * (radius + support + margin)))
                requests[index] = replace(request, routing_ports=tuple(ports), preferred_centers=tuple(centers),
                    preferred_angles=tuple(angle + offset for offset in
                    (0, 7.5, -7.5, 15, -15, 30, -30, 45, -45, 60, -60, 90, -90, 135, -135, 180)))
        placed, unplaced = layout_labels(requests, obstacles, bounds, clearance, candidate_limit=128, improve_budget=120)
        print(json.dumps({'layout_phase': 'main_external_callouts', 'changed': len(changed),
                          'placed': len(placed), 'unplaced': len(unplaced)}), file=sys.stderr, flush=True)
    # Try whole-name wraps and upright/slanted text for remaining owner labels.
    for failure in list(unplaced):
        index = next(i for i, request in enumerate(requests) if request.key == failure['key'])
        request, spec = requests[index], specs[failure['key']]
        if request.key not in changed or request.key.startswith('point:'):
            continue
        print(json.dumps({'layout_phase': 'main_wrap_rotate_retry', 'key': request.key,
                          'remaining': len(unplaced)}), file=sys.stderr, flush=True)
        lines_options = [spec['lines']]
        if request.key.startswith('owner:'):
            value = ''.join(spec['lines'])
            for chars in (8, 6, 4, 12):
                lines = wrap_owner_name(value, chars)
                if len(lines) <= 4 and lines not in lines_options:
                    lines_options.append(lines)
        fixed = list(obstacles) + [label.box for label in placed]
        # Preserve other leaders' allowed fan-out departure zones in the
        # label-to-label checks instead of turning them into hard obstacles.
        for other in placed:
            if other.leader is None:
                continue
            line = other.leader
            if request.departure_zone is not None and other.departure_zone is not None and request.departure_zone.intersects(other.departure_zone):
                line = line.difference(request.departure_zone.union(other.departure_zone))
            if not line.is_empty:
                fixed.append(line)
        for height in dict.fromkeys((spec['height'], profile['drawing']['minimum_text_mm'] * unit)):
            solved = False
            for lines in lines_options:
                for angle in (0, 30, -30, 60, -60, 90):
                    if abs(angle) > profile['drawing'].get('owner_max_rotation_deg',90):
                        continue
                    alternative = replace(request, text='\n'.join(lines), rotation=angle,
                        height=height * (1.4 if request.key.startswith('point:') else 1.5 * len(lines) + .2),
                        width=max(font_width(line, height, spec['style'], profile) for line in lines))
                    if request.key.startswith('point:'):
                        alternative=point_request_at_font(alternative,height,profile)
                    options, _ = layout_labels([alternative], fixed, bounds, clearance, candidate_limit=256,
                                               association_context=requests)
                    for label in options:
                        from labeling import _conflicts
                        if any(_conflicts(label, other, clearance) for other in placed):
                            continue
                        requests[index] = alternative
                        placed.append(label)
                        spec.update(lines=lines, height=height)
                        unplaced = [item for item in unplaced if item['key'] != request.key]
                        solved = True
                        break
                    if solved:
                        break
                if solved:
                    break
            if solved:
                break
    return requests, placed, unplaced, changed


def layout_with_separator_gaps(requests, obstacles, bounds, clearance, context_lines,
                               context_sources, unit, placed=None, unplaced=None, anchor_options=None, protected_stub_mm=3.0):
    """Trim display separators around annotations; source rings are immutable.

    A three-millimetre branch at every separator's actual start remains a hard
    obstacle. Only a successful, independently audited layout can replace the
    strict result. Obstacle slots stay stable, including every point circle.
    """
    if placed is None or unplaced is None:
        placed, unplaced = layout_labels(requests, obstacles, bounds, clearance)
    report = {"attempted": False, "accepted": False, "protected_start_mm": protected_stub_mm,
              "source_boundary_modified": False, "changes": []}
    if not any(item["key"].startswith("owner:") for item in unplaced):
        return placed, unplaced, obstacles, context_lines, report
    adjustable = [i for i, source in enumerate(context_sources) if source is not None]
    if not adjustable:
        return placed, unplaced, obstacles, context_lines, report
    if all(context_sources[i].get("independent_display_stub") for i in adjustable):
        report["reason"] = "all_separators_independent_display_stub"
        return placed, unplaced, obstacles, context_lines, report
    report["attempted"] = True
    stubs, retry_obstacles = {}, list(obstacles)
    for i in adjustable:
        line, source = context_lines[i], context_sources[i]
        # The measured branch may begin a small tolerated gap from the target
        # junction. Protect the nearest point ON the displayed branch as well.
        starts=[line.interpolate(line.project(Point(xy))) for xy in source.get('protected_anchors',[source['anchor']])]
        stubs[i] = line if source.get('independent_display_stub') else line.intersection(
            unary_union([start.buffer(protected_stub_mm * unit) for start in starts]))
        retry_obstacles[i + 1] = stubs[i].buffer(SEPARATOR_HALF_MM * unit)
    retry_placed, retry_unplaced = layout_labels(requests, retry_obstacles, bounds, clearance)
    retry_requests, retry_placed, retry_unplaced, anchor_changes = place_owner_alternatives(
        requests, retry_placed, retry_unplaced, retry_obstacles, bounds, clearance, anchor_options or {})
    report["anchor_changes"] = anchor_changes

    def score(failures):
        return (sum(item["key"].startswith("owner:") for item in failures), len(failures))

    report["before_missing"] = score(unplaced)
    report["candidate_missing"] = score(retry_unplaced)
    if score(retry_unplaced) >= score(unplaced):
        report["reason"] = "no_improvement"
        return placed, unplaced, obstacles, context_lines, report
    # Rounded polygon buffers approximate corner arcs. A 0.01 mm guard keeps
    # the later stroke-buffer audit clear even at those discretised corners.
    padding = clearance + SEPARATOR_HALF_MM * unit + max(1e-6, unit * 0.01)
    masks = [label.box.buffer(padding) for label in retry_placed]
    masks += [label.leader.buffer(padding) for label in retry_placed if label.leader is not None]
    mask = unary_union(masks)
    final_lines, final_obstacles = list(context_lines), list(obstacles)
    for i in adjustable:
        line = unary_union([context_lines[i].difference(mask), stubs[i]])
        final_lines[i] = line
        final_obstacles[i + 1] = line.buffer(SEPARATOR_HALF_MM * unit)
        cut = context_lines[i].difference(line)
        if cut.length > 1e-8:
            report["changes"].append({"separator_index": i, "kind": context_sources[i]["kind"],
                "anchor": context_sources[i]["anchor"], "removed_length_m": cut.length,
                "original_geometry": mapping(context_lines[i]), "display_geometry": mapping(line),
                "protected_geometry": mapping(stubs[i])})
    audit = audit_placements(retry_placed, final_obstacles, bounds, clearance, retry_requests)
    report["final_collision_check"] = audit
    if any(value for value in audit.values() if isinstance(value, (int, float))):
        report["reason"] = "final_geometry_audit_failed"
        return placed, unplaced, obstacles, context_lines, report
    report["accepted"] = True
    requests[:] = retry_requests
    return retry_placed, retry_unplaced, final_obstacles, final_lines, report


def run_pal_worker(input_path, result_path, qgis_root):
    candidates = list((qgis_root / "apps").glob("Python*/python.exe"))
    if len(candidates) != 1:
        raise RuntimeError("QGIS Python runtime could not be identified; use --qgis-root")
    environment = os.environ.copy()
    # The installed QGIS runtime needs its own DLL family. Isolate only this
    # child process; ArcGIS Pro and the user's PATH remain unchanged.
    windows = Path(os.environ.get("WINDIR", "C:/Windows"))
    environment["PATH"] = os.pathsep.join(str(path) for path in
        (qgis_root / "bin", qgis_root / "apps/qgis/bin", qgis_root / "apps/Qt5/bin",
         candidates[0].parent, windows / "System32", windows, windows / "System32/Wbem"))
    for key in ("PYTHONHOME", "PROJ_LIB", "PROJ_DATA", "GDAL_DATA", "GDAL_DRIVER_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
        environment.pop(key, None)
    environment["PYTHONPATH"] = str(qgis_root / "apps/qgis/python")
    environment["QGIS_PREFIX_PATH"] = str(qgis_root / "apps/qgis")
    environment["QT_PLUGIN_PATH"] = str(qgis_root / "apps/Qt5/plugins")
    environment["QT_QPA_PLATFORM"] = "offscreen"
    environment["GDAL_DATA"] = str(qgis_root / "share/gdal")
    environment["PROJ_DATA"] = str(qgis_root / "share/proj")
    command = [str(candidates[0]), str(ROOT / "code/qgis_label_worker.py"), str(input_path), str(result_path),
               "--qgis-root", str(qgis_root)]
    completed = subprocess.run(command, env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace")
    result_path.with_suffix(".log").write_text(completed.stdout + completed.stderr, encoding="utf-8")
    if completed.returncode:
        raise RuntimeError("QGIS/PAL worker failed; see " + str(result_path.with_suffix(".log")))


def annotate(features, main, points, output, mode, render=True, profile=None, context=None, pal_file=None,
             scale_override=None, text_factor=1.0, wrap_chars=None):
    profile = profile or load_profile()
    drawing = profile["drawing"]
    geometry = main["geometry"]
    scale, frame = map_frame(geometry, profile, scale_override)
    unit = scale / 1000
    path = template_path(profile)
    template_report, protected = None, []
    if path:
        source_doc, frame, protected, template_report = prepare_template(
            path, scale, (frame.centroid.x, frame.centroid.y), drawing["template_base_scale"])
        doc = new_document(profile, source_doc)
    else:
        doc = new_document(profile)
    model = doc.modelspace()
    x0, y0, x1, y1 = frame.bounds
    context = context or neighbor_context(features, main, frame, unit, profile)
    # All deleted/extended neighbor lines belong only to this display layer.
    context_lines = []
    context_sources = []
    if drawing["context_mode"] == "full":
        for feature in features:
            if feature is main:
                continue
            clipped = feature["geometry"].boundary.intersection(frame)
            for line in line_parts(clipped):
                context_lines.append(line)
                context_sources.append(None)
    else:
        for separator in context["separators"]:
            line = separator["geometry"]
            context_lines.append(line)
            context_sources.append(separator)
    separator_visibility=[]
    if drawing.get('minimum_separator_length_mm',0)>0:
        context_lines,separator_visibility=ensure_separator_visibility(context_lines,context_sources,
            features,geometry,frame.buffer(-.5*unit),unit,drawing['minimum_separator_length_mm'])
    write_rings(model, geometry, "PARCEL_BOUNDARY", main["oid"])
    if not path:
        model.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True, dxfattribs={"layer": "FRAME"})
    circle_radius = drawing["point_diameter_mm"] * unit / 2
    point_symbols, tiny_hole_exceptions = point_symbol_plan(points, geometry, unit, profile)
    symbol_lookup = {s['name']: s for s in point_symbols}
    point_radii = {s['name']: s['diameter_mm'] * unit / 2 for s in point_symbols}
    obstacles = [geometry.boundary.buffer(0.15 * unit)] + [line.buffer(SEPARATOR_HALF_MM * unit) for line in context_lines]
    requests, specs, point_circles, owner_anchor_options = [], {}, {}, {}
    angle_rings = {}
    for point in points:
        xy = point["xy"]
        local_radius = point_radii[point['name']]
        add_point_symbol(model, xy, unit, profile, symbol_lookup[point['name']])
        obstacles.append(Point(xy).buffer(local_radius))
        own_circle = len(obstacles) - 1
        point_circles[point["name"]] = own_circle
        own_contacts = tuple(i + 1 for i, line in enumerate(context_lines)
                             if line.distance(Point(xy)) <= 1e-8 or
                             (context_sources[i] is not None and
                              math.dist(xy, context_sources[i]["anchor"]) <= 0.001 and
                              point.get("nearest_vertex_distance_m", 0) <= 0.001))
        key = "point:" + point["name"]
        height = max(drawing["minimum_point_text_mm"], drawing["point_text_mm"] * text_factor) * unit
        part, ring, source_ring = point_ring(point, geometry)
        envelope_height,envelope_width=point_text_envelope(point['name'],height,profile)
        requests.append(LabelRequest(key, point["name"], xy, envelope_height,envelope_width,
                                     150 if point.get('junction_required') else 100,
                                     preferred_angles=point_angles(point, geometry, angle_rings),
                                     allowed_region=point_allowed_region(point, geometry, frame,
                                                                         drawing["max_point_label_offset_mm"] * unit),
                                     peripheral_ring=source_ring,
                                     max_distance=drawing["max_point_label_offset_mm"] * unit,
                                     allow_leader=False,
                                     critical=point.get('junction_required', False),
                                     position_step=drawing.get('point_position_step_mm',0)*unit,
                                     own_obstacles=(0, own_circle, *own_contacts),
                                     no_leader_distance=(drawing['max_point_label_offset_mm']*unit if drawing.get('uniform_J_font')
                                         else local_radius+drawing['clearance_mm']*unit+drawing['point_label_no_leader_gap_mm']*unit),
                                     association_group="boundary_points:%s:%s" % (part, ring)))
        specs[key] = {"lines": [point["name"]], "height": height, "style": "LATIN", "layer": "POINT_LABEL",
                      "part": part, "ring": ring, "peripheral": True}
    boundary_regions = list(context['label_regions'])
    uncovered_lbl = str(drawing.get("uncovered_owner_label") or "国有土地").strip() or "国有土地"
    boundary_regions += [{**region, "relation": "unspecified_boundary", "display_override": uncovered_lbl}
                      for region in context.get("uncovered_regions", [])]
    feature_lookup = {feature["oid"]: feature for feature in features}
    if drawing['repeat_four_sides']:
        def _resolve_region_owner(reg):
            if reg.get("display_override"):
                return reg["display_override"]
            feat = feature_lookup.get(reg.get("oid"))
            return boundary_owner_text(feat, profile) if feat is not None else uncovered_lbl
        owner_style = drawing.get("owner_label_style", "classic")
        dedup_mode = drawing.get("owner_dedup_mode", "off")
        if owner_style == "sector_centered" or dedup_mode == "smart_cap":
            boundary_regions = clean_four_side_regions(
                boundary_regions, context, geometry, owner_resolver=_resolve_region_owner, dedup_mode=dedup_mode
            )
        else:
            boundary_regions = four_side_regions(boundary_regions, context, geometry, owner_resolver=_resolve_region_owner)
    owner_regions = ([{"oid": main['oid'], 'geometry': geometry.intersection(frame), 'relation': 'target'}]
                     if drawing['show_internal_owner'] and owner_text(main, profile) else []) + boundary_regions
    polygons = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    from sector_layout import build_exterior_sectors, match_contact_sector
    exterior_sectors = build_exterior_sectors(geometry, context_lines, frame.buffer(-unit), unit)
    owner_point_anchors = set()
    owner_circle_blockers = unary_union([obstacles[index] for index in point_circles.values()]).buffer(
        drawing["clearance_mm"] * unit + 1e-7)
    for region_index, region in enumerate(owner_regions):
        feature = feature_lookup.get(region["oid"], {"oid": None, "attributes": {}})
        visible = region["geometry"].intersection(frame.buffer(-unit))
        owner = owner_text(feature, profile) if feature is main else region.get("display_override") or boundary_owner_text(feature, profile)
        source_ring, exterior_allowed = None, None
        if feature is not main:
            part = region.get("part")
            ring = region.get("ring", 0)
            if part is None:
                part = min(range(len(polygons)), key=lambda i: polygons[i].exterior.distance(region["geometry"]))
            source_ring = polygons[part].exterior if ring == 0 else polygons[part].interiors[ring - 1]
            marker = {"part": part, "ring": ring, "xy": source_ring.coords[0]}
            exterior_allowed = point_allowed_region(marker, geometry, frame.buffer(-unit),
                                                     drawing["max_owner_label_offset_mm"] * unit)
            direction = region.get('display_direction')
            if direction and not region.get('wraparound_layout'):
                px0, py0, px1, py1 = polygons[part].bounds
                cx, cy = (px0 + px1) / 2, (py0 + py1) / 2
                directional_bounds = {'east': box(cx, y0, x1, y1), 'west': box(x0, y0, cx, y1),
                    'north': box(x0, cy, x1, y1), 'south': box(x0, y0, x1, cy)}
                exterior_allowed = exterior_allowed.intersection(directional_bounds[direction])
            if ring:
                visible = exterior_allowed
            else:
                visible = visible.intersection(exterior_allowed)
        available = visible if not visible.is_empty else region["geometry"]
        component=owner_region_component(available,region['geometry'])
        bx0, by0, bx1, by1 = component.bounds
        ptol = max(0.5 * unit, min(bx1 - bx0, by1 - by0) * 0.02)
        if len(getattr(component.exterior, 'coords', ())) > 200:
            simp_c = component.simplify(0.2 * unit, preserve_topology=True)
            anchor = polylabel(simp_c, tolerance=ptol) if (not simp_c.is_empty and simp_c.area > 0) else polylabel(component, tolerance=ptol)
            if not component.covers(anchor):
                anchor = polylabel(component, tolerance=ptol)
        else:
            anchor = polylabel(component, tolerance=ptol)
        owner_circle, owner_point = (), None
        if source_ring is not None:
            contacts = owner_contact_lines(region, context, part, ring)
            candidates = [line.interpolate(i / 16, normalized=True)
                          for line in sorted(contacts, key=lambda line: line.length, reverse=True)[:8]
                          for i in range(1, 16)]
            if candidates:
                anchor, owner_circle, owner_point = choose_owner_anchor(
                    candidates, anchor, points, contacts, point_circles, circle_radius,
                    drawing["clearance_mm"] * unit, owner_point_anchors, owner_circle_blockers,
                    region.get('display_direction'), radii=point_radii)
                if owner_point:
                    owner_point_anchors.add(owner_point)
        height = max(drawing["minimum_text_mm"], drawing["owner_text_mm"] * text_factor) * unit
        row_chars = 18 if feature is main else (wrap_chars or drawing["neighbor_text_max_chars"])
        if feature is not main:
            section = component.intersection(LineString([(x0, anchor.y), (x1, anchor.y)]))
            segments = [section] if section.geom_type == "LineString" else list(getattr(section, "geoms", []))
            widths = [line.length for line in segments if line.distance(anchor) < 1e-6]
            if widths:
                row_chars = max(2, min(row_chars, int(max(0, max(widths) - 5 * unit) / font_width("国", height, "CJK", profile))))
        lines = wrap_owner_name(owner, row_chars)
        if feature is not main and drawing["show_neighbor_parcel_ids"] and neighbor_display_id(feature, profile):
            lines.append(neighbor_display_id(feature, profile))
        key = "owner:%s:%s" % (feature["oid"], region_index)
        if source_ring is not None and contacts:
            free_parts = sorted(line_parts(unary_union(contacts).difference(owner_circle_blockers)),
                                key=lambda line: line.length, reverse=True)[:16]
            options = []
            for fraction in (.5, .25, .75):
                for line in free_parts:
                    location = line.interpolate(fraction, normalized=True)
                    if not frame.buffer(-unit).covers(location):
                        continue
                    incident = owner_separator_departures(location, context_lines, context_sources)
                    options.append({"anchor": (location.x, location.y), "own_obstacles": (0, *incident)})
            owner_anchor_options[key] = options[:16]
        requests.append(LabelRequest(key, "\n".join(lines), (anchor.x, anchor.y),
                                     height * (1.5 * len(lines) + 0.2),
                                     max(font_width(line, height, "CJK", profile) for line in lines),
                                     120 if feature is main else 110,
                                     max_distance=drawing["max_owner_label_offset_mm"] * unit,
                                     allowed_region=visible, allow_leader=source_ring is not None and not drawing.get('owner_group_radius_mm',0),
                                     own_obstacles=(0, *owner_circle, *owner_separator_departures(
                                         anchor, context_lines, context_sources)) if source_ring is not None else (),
                                     no_leader_distance=drawing['owner_no_leader_gap_mm'] * unit if source_ring is not None else 0,
                                     association_geometry=unary_union(contacts) if source_ring is not None and contacts else None,
                                     peripheral_ring=source_ring,
                                     association_group="boundary_owners:%s:%s" % (part, ring) if source_ring is not None else None,
                                     required=True, leader_style=drawing.get('owner_leader_style','legacy')))
        direction = region.get('display_direction')
        if direction:
            vx, vy = {'east': (1, 0), 'west': (-1, 0), 'north': (0, 1), 'south': (0, -1)}[direction]
            support = (requests[-1].width if vx else requests[-1].height) / 2 + 2 * unit
            requests[-1] = replace(requests[-1], preferred_centers=tuple(
                (anchor.x + vx * support * factor, anchor.y + vy * support * factor)
                for factor in (1, 1.5, 2)))
        sector_poly = None
        if source_ring is not None and ring == 0 and contacts and exterior_sectors:
            sector_poly = match_contact_sector(unary_union(contacts), exterior_sectors, geometry, unit)
        specs[key] = {"lines": lines, "height": height, "style": "CJK",
                      "layer": "OWNER_LABEL", "exterior_allowed": exterior_allowed,
                      "sector_polygon": sector_poly,
                      "oid": feature["oid"], "relation": region["relation"], "region": region,
                      "source_ring": source_ring, "peripheral": feature is not main,
                      "owner_anchor_point": owner_point,
                      'display_direction': region.get('display_direction'),
                      "part": part if feature is not main else None, "ring": ring if feature is not main else None}
    # Reserve the compass before laying out labels.
    obstacles.extend(protected)
    if not path:
        nx, ny = x1 - 8 * unit, y1 - 8 * unit
        obstacles.append(box(nx - 3 * unit, ny - 6 * unit, nx + 3 * unit, ny + 3 * unit))
        model.add_line((nx, ny - 5 * unit), (nx, ny), dxfattribs={"layer": "NOTE"})
        model.add_solid([(nx, ny), (nx - 0.8 * unit, ny - 2 * unit),
                         (nx + 0.8 * unit, ny - 2 * unit)], dxfattribs={"layer": "NOTE"})
        add_text(model, "N", (nx, ny + 1.7 * unit), 2.5 * unit, style="LATIN")
    clearance = drawing["clearance_mm"] * unit
    for index, request in enumerate(requests):
        if specs[request.key].get('relation') == 'target':
            requests[index], updates = fit_target_owner(request, specs[request.key], owner_text(main, profile),
                geometry, obstacles, frame.buffer(-.5 * unit), unit, profile, context_lines, context_sources)
            specs[request.key].update(updates)
    requests, pal_seed_count = apply_pal_seeds(requests, pal_file)
    placed, unplaced = layout_labels(requests, obstacles, frame.buffer(-0.5 * unit), clearance)
    primary_unplaced = list(unplaced)
    requests, placed, unplaced, point_font_retries = shrink_point_labels(
        requests, specs, placed, unplaced, obstacles, frame.buffer(-.5 * unit), unit, profile)
    main_callouts = []
    if drawing['main_callouts'] and unplaced and not drawing.get('owner_group_radius_mm',0):
        requests, placed, unplaced, main_callouts = main_map_callouts(
            requests, specs, placed, unplaced, obstacles, frame.buffer(-.5 * unit), geometry,
            point_circles, unit, profile)
    callouts = []
    # Explicit callouts can leave an owner's narrow area. Their anchor remains
    # on the observed contact boundary; ordinary owner labels stay inside.
    for failure in ([] if drawing['main_callouts'] else primary_unplaced):
        key = failure["key"]
        if not key.startswith("owner:") or specs[key]["relation"] == "target":
            continue
        spec = specs[key]
        region = spec["region"]
        contact_lines = owner_contact_lines(region, context, spec["part"], spec["ring"])
        candidates = [line.interpolate(fraction, normalized=True)
                      for line in sorted(contact_lines, key=lambda line: line.length, reverse=True)[:8]
                      for fraction in (0.25, 0.5, 0.75)]
        if region["relation"] == "shared_edge":
            # Coordinate rounding can fragment exact intersections. Search only
            # the already-confirmed neighbor's support on unchanged source rings.
            support = feature_lookup[spec["oid"]]["geometry"].buffer(drawing["adjacency_tolerance_m"])
            polygons = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
            for part_index, polygon in enumerate(polygons):
                if part_index != spec["part"]:
                    continue
                line = LineString(polygon.exterior.coords)
                samples = max(4, min(1000, math.ceil(line.length / max(unit, 1e-3))))
                candidates += [p for i in range(samples) if support.covers(
                    p := line.interpolate((i + 0.5) / samples, normalized=True))]
        candidates = [p for p in candidates if frame.buffer(-unit).covers(p)]
        if not candidates:
            continue
        anchor, owner_circle, owner_point = choose_owner_anchor(
            candidates, Point(requests[next(i for i, item in enumerate(requests) if item.key == key)].anchor),
            points, contact_lines, point_circles, circle_radius, clearance,
            owner_point_anchors - {spec.get("owner_anchor_point")}, owner_circle_blockers, radii=point_radii)
        if owner_point:
            owner_point_anchors.add(owner_point)
        spec["owner_anchor_point"] = owner_point
        owner_feature = feature_lookup.get(spec["oid"], {"attributes": {}})
        owner = region.get("display_override") or boundary_owner_text(owner_feature, profile)
        callout_chars = wrap_chars or min(12, drawing["neighbor_text_max_chars"])
        lines = wrap_owner_name(owner, callout_chars)
        neighbor_id = neighbor_display_id(owner_feature, profile)
        if drawing["show_neighbor_parcel_ids"] and neighbor_id:
            lines.append(str(neighbor_id))
        index = next(i for i, request in enumerate(requests) if request.key == key)
        request = requests[index]
        requests[index] = replace(request, text="\n".join(lines), anchor=(anchor.x, anchor.y),
                                  height=spec["height"] * (1.5 * len(lines) + 0.2),
                                  width=max(font_width(line, spec["height"], "CJK", profile) for line in lines),
                                  max_distance=drawing["max_owner_label_offset_mm"] * unit,
                                  allowed_region=spec["exterior_allowed"], peripheral_ring=spec["source_ring"],
                                  own_obstacles=(0, *owner_circle, *owner_separator_departures(
                                      anchor, context_lines, context_sources)), allow_leader=True, preferred_centers=())
        spec.update(lines=lines, callout=True)
        callouts.append(key)
    if callouts:
        requests, pal_seed_count = apply_pal_seeds(requests, pal_file)
        placed, unplaced = layout_labels(requests, obstacles, frame.buffer(-0.5 * unit), clearance)
    for failure in ([] if drawing['main_callouts'] else unplaced):
        key = failure["key"]
        if key.startswith("owner:") and specs[key]["source_ring"] is not None:
            request = next(item for item in requests if item.key == key)
            spec = specs[key]
            pairs = paired_owner_candidates(request, owner_contact_lines(
                spec["region"], context, spec["part"], spec["ring"]), owner_circle_blockers,
                obstacles, context_lines, context_sources, unit)
            owner_anchor_options[key] = (pairs + owner_anchor_options.get(key, []))[:16]
    requests, placed, unplaced, anchor_changes = place_owner_alternatives(
        requests, placed, unplaced, obstacles, frame.buffer(-0.5 * unit), clearance,
        {} if drawing['main_callouts'] else owner_anchor_options)
    placed, unplaced, obstacles, display_context, separator_gaps = layout_with_separator_gaps(
        requests, obstacles, frame.buffer(-0.5 * unit), clearance, context_lines, context_sources, unit,
        placed, unplaced, owner_anchor_options, max(3,drawing.get('minimum_separator_length_mm',0)))
    for change in anchor_changes + (separator_gaps.get("anchor_changes", []) if separator_gaps["accepted"] else []):
        specs[change["key"]]["owner_anchor_point"] = change.get("owner_anchor_point")
    display_context, early_fragments = remove_floating_separator_parts(display_context, context_sources, unit)
    display_context, separator_tail_cleanup = trim_winding_separator_tails(display_context, context_sources, unit)
    for index, line in enumerate(display_context):
        obstacles[index + 1] = line.buffer(SEPARATOR_HALF_MM * unit)
    requests, placed, association_failures, association_rechecks = repair_owner_associations(
        requests, placed, obstacles, frame.buffer(-.5 * unit), clearance)
    unplaced.extend(association_failures)
    placed, removed_owner_leaders = remove_clear_owner_leaders(requests, placed, clearance)
    display_context, separator_length_review = adapt_separator_lengths(display_context, context_sources,
        placed, requests, features, geometry, frame.buffer(-.5 * unit), unit, clearance)
    display_context, separator_fragment_cleanup = remove_floating_separator_parts(display_context, context_sources, unit)
    separator_fragment_cleanup = early_fragments + separator_fragment_cleanup
    for index, line in enumerate(display_context):
        obstacles[index + 1] = line.buffer(SEPARATOR_HALF_MM * unit)
    requests, placed, unplaced, obstacles, separator_guards = guard_separator_fragments(
        requests, placed, unplaced, obstacles, display_context, frame.buffer(-.5 * unit), unit, clearance)
    owner_cleanup_retries=[]
    if not drawing.get('owner_group_radius_mm',0):
        requests, placed, unplaced, owner_cleanup_retries = retry_owners_after_display_cleanup(
            requests, specs, placed, unplaced, obstacles, frame.buffer(-.5 * unit), unit, profile)
    owner_groups, owner_branch_edges = None, []
    if drawing.get('owner_group_radius_mm',0)>0:
        requests, placed, unplaced, owner_groups, owner_branch_edges = consolidate_owner_labels(
            requests,specs,placed,unplaced,obstacles,geometry,points,point_circles,
            frame.buffer(-.5*unit),unit,profile,lambda text,height:font_width(text,height,'CJK',profile),features)
        # Consolidation frees text space. Keep the chosen uniform J size and
        # retry movement with every accepted branch and owner fixed.
        owners=[p for p in placed if not p.key.startswith('point:')]
        point_requests=[r for r in requests if r.key.startswith('point:')]
        fixed=obstacles+[p.box for p in owners]+owner_branch_edges
        fixed += [p.leader for p in owners if p.leader is not None]
        retried,missing=layout_labels(point_requests,fixed,frame.buffer(-.5*unit),clearance,
            candidate_limit=384,improve_budget=300,association_context=requests)
        critical={r.key for r in point_requests if r.critical}
        def point_score(failures):
            return (sum(f['key'] in critical for f in failures),sum(f['key'].startswith('point:') for f in failures))
        if point_score(missing)<=point_score(unplaced):
            placed=owners+retried
            unplaced=[f for f in unplaced if not f['key'].startswith('point:')]+missing
        for line in owner_branch_edges:
            model.add_lwpolyline(list(line.coords),dxfattribs={'layer':'OWNER_BRANCH'})
    # --- Stage B: refine independent separator stubs toward neighbor-label seams
    # once owner annotations are stable (post consolidate / callout layout).
    harmony_refine_report = {"refined": [], "skipped": [], "note": "disabled"}
    if refine_azimuths_with_labels is not None and context_sources:
        try:
            stub_length = min(
                drawing["neighbor_band_mm"] * unit,
                (drawing.get("schematic_length_mm") or drawing["neighbor_band_mm"] * 0.5) * unit,
            )
            # Rebuild a separator-like list parallel to display_context for sites_from_context.
            sep_view = []
            for i, source in enumerate(context_sources):
                if source is None:
                    sep_view.append({"geometry": display_context[i], "kind": "context"})
                    continue
                row = dict(source)
                row["geometry"] = display_context[i]
                sep_view.append(row)
            fake_context = {"separators": sep_view}
            sites = sites_from_context(fake_context, geometry, geometry.boundary, stub_length)
            placed_by_oid = {}
            for label in placed:
                if not label.key.startswith("owner:"):
                    continue
                spec = specs.get(label.key) or {}
                if not spec.get("peripheral"):
                    continue
                oid = spec.get("oid")
                placed_by_oid.setdefault(oid,[]).append({
                    "center": tuple(label.center),
                    "aabb": label.box,
                    "leader": label.leader,
                    "name": label.text,
                })
            extra_leaders = [p.leader for p in placed if p.leader is not None]+list(owner_branch_edges)
            # Hard clear: stay in frame, outside parcel core, no fold-back on red line,
            # and do not intersect placed text (same padding spirit as batch_engine audit).
            frame_check = prep(frame)
            core = geometry.buffer(-max(drawing["adjacency_tolerance_m"] / 5, 1e-7))
            core_check = prep(core)
            text_pad = 0.525 * unit
            text_obstacles = []
            for lab in placed:
                try:
                    lab_box = getattr(lab, "box", None)
                    if lab_box is not None and not lab_box.is_empty:
                        tb = lab_box.buffer(text_pad - 1e-7)
                        prepare(tb)
                        text_obstacles.append(tb)
                except Exception:
                    continue
            text_obs_tree = STRtree(text_obstacles) if text_obstacles else None
            protected_obstacles = [g.buffer(text_pad + unit) for g in protected]
            for po in protected_obstacles:
                prepare(po)
            prot_obs_tree = STRtree(protected_obstacles) if protected_obstacles else None
            dc_tree = STRtree(display_context) if display_context else None
            extra_leader_tree = STRtree(extra_leaders) if extra_leaders else None
            circle_list = [obstacles[idx] for idx in point_circles.values()]
            circle_tree = STRtree(circle_list) if circle_list else None
            other_feats = [f for f in features if f is not main]
            feat_geoms = [f['geometry'] for f in other_feats]
            for fg in feat_geoms:
                prepare(fg)
            feat_tree = STRtree(feat_geoms) if feat_geoms else None
            feat_owner_names = [boundary_owner_text(f, profile) for f in other_feats]
            feat_oids = [f['oid'] for f in other_feats]
            def _refine_clear(line):
                try:
                    if not frame_check.covers(line):
                        return False
                    if core_check.intersects(line) and line.intersection(core).length > 1e-7:
                        return False
                    if stub_passes_audit is not None and not stub_passes_audit(
                            line, (line.coords[0][0], line.coords[0][1]),
                            geometry.boundary, geometry):
                        return False
                    if text_obs_tree is not None and len(text_obs_tree.query(line, predicate='intersects')):
                        return False
                    if prot_obs_tree is not None and len(prot_obs_tree.query(line, predicate='intersects')):
                        return False
                    root = Point(line.coords[0])
                    if dc_tree is not None:
                        for di in dc_tree.query(line.buffer(.15 * unit, quad_segs=2)):
                            other_line = display_context[int(di)]
                            if other_line.distance(root) < 1e-7:
                                continue
                            if line.distance(other_line) < .15 * unit:
                                return False
                    if not divider_tail_is_readable(line, display_context, unit):
                        return False
                    if extra_leader_tree is not None:
                        for li in extra_leader_tree.query(line.buffer(.2 * unit, quad_segs=2)):
                            if line.distance(extra_leaders[int(li)]) < .2 * unit:
                                return False
                    if circle_tree is not None:
                        for ci in circle_tree.query(line.buffer(.15 * unit, quad_segs=2)):
                            circle = circle_list[int(ci)]
                            if not circle.covers(root) and line.distance(circle) < .15 * unit:
                                return False
                    source = next((src for src in context_sources if src and Point(src['anchor']).distance(root) < 1e-7), None)
                    if source and feat_tree is not None:
                        own = set(source['neighbor_oids'])
                        names = {boundary_owner_text(f, profile) for f in features if f['oid'] in own}
                        for fi in feat_tree.query(line, predicate='intersects'):
                            idx_f = int(fi)
                            if feat_oids[idx_f] in own or feat_owner_names[idx_f] in names:
                                continue
                            if line.relate_pattern(feat_geoms[idx_f], 'T********'):
                                return False
                    return True
                except Exception:
                    return False
            report = refine_azimuths_with_labels(
                sites, placed_by_oid, geometry.boundary,
                clear_fn=_refine_clear,
                extra_leaders=extra_leaders,
                improve_threshold=40.0,
                parcel_geom=geometry,
                extra_obstacles=text_obstacles,
            )
            # Write accepted geometries back; re-check audit and discard on failure.
            applied_refined = []
            for row in report.refined:
                idx = row["separator_index"]
                if not (0 <= idx < len(display_context)):
                    continue
                new_geom = row["geometry"]
                anchor_xy = None
                if context_sources[idx] is not None:
                    anchor_xy = context_sources[idx].get("anchor")
                if anchor_xy is None and new_geom is not None and not new_geom.is_empty:
                    anchor_xy = new_geom.coords[0]
                ok = True
                if not _refine_clear(new_geom):
                    ok = False
                elif stub_passes_audit is not None and anchor_xy is not None:
                    ok = stub_passes_audit(new_geom, tuple(anchor_xy), geometry.boundary, geometry)
                if not ok:
                    row["accepted"] = False
                    row["reason"] = "post_apply_audit_failed"
                    report.skipped.append(row)
                    continue
                applied_refined.append(row)
                display_context[idx] = new_geom
                if context_sources[idx] is not None:
                    context_sources[idx] = dict(context_sources[idx])
                    context_sources[idx]["geometry"] = new_geom
                    context_sources[idx]["harmony_mode"] = row.get("mode")
                    context_sources[idx]["harmony_score"] = row.get("score")
                    context_sources[idx]["stabs_label"] = bool(
                        (row.get("diagnostics") or {}).get("penalties", {}).get("stab_left_aabb")
                        or (row.get("diagnostics") or {}).get("penalties", {}).get("stab_right_aabb")
                    )
                    method = str(context_sources[idx].get("method") or "")
                    suffix = row.get("method_suffix") or "neighbor_harmony_refined"
                    if suffix not in method:
                        context_sources[idx]["method"] = method + ("/" if method else "") + suffix
                obstacles[idx + 1] = new_geom.buffer(SEPARATOR_HALF_MM * unit)
            report.refined = applied_refined
            harmony_refine_report = {
                "refined": [
                    {"separator_index": r["separator_index"], "mode": r.get("mode"),
                     "score": r.get("score"), "baseline_score": r.get("baseline_score"),
                     "left_name": r.get("left_name"), "right_name": r.get("right_name"),
                     "accepted": True}
                    for r in report.refined
                ],
                "skipped": [
                    {"separator_index": r["separator_index"], "mode": r.get("mode"),
                     "score": r.get("score"), "baseline_score": r.get("baseline_score"),
                     "reason": r.get("reason"), "accepted": False}
                    for r in report.skipped
                ],
                "note": "post_owner_label_refine",
            }
        except Exception as exc:  # keep drawing even if refine fails
            harmony_refine_report = {"refined": [], "skipped": [], "note": "refine_error", "error": repr(exc)}
    requests,placed,owner_size_restoration=restore_unled_owner_sizes(requests,specs,placed,
        obstacles,owner_branch_edges,frame.buffer(-.5*unit),unit,profile,owner_groups)
    critical_keys={r.key for r in requests if r.critical}
    critical_pending_before_recovery=any(f['key'] in critical_keys for f in unplaced)
    requests,placed,unplaced,point_recovery= recover_point_labels(requests,placed,unplaced,
        obstacles,owner_branch_edges,geometry,frame.buffer(-.5*unit),clearance,unit,owner_groups,specs,profile)
    if any(f['key'] in {r.key for r in requests if r.critical} for f in unplaced):
        from point_association import recover_joint_points
        requests,placed,unplaced,joint_recovery=recover_joint_points(requests,placed,unplaced,
            obstacles,owner_branch_edges,geometry,frame.buffer(-.5*unit),clearance,unit,specs,profile)
        point_recovery.extend(joint_recovery)
    requests,placed,unplaced,junction_font_exceptions=retry_junction_labels(requests,specs,placed,unplaced,
        obstacles,owner_branch_edges,frame.buffer(-.5*unit),unit,profile)
    # On ultra-large dense parcels, only re-run recover_joint_points if retry_junction_labels actually altered fonts.
    _is_huge_dense = (geometry is not None and not geometry.is_empty and float(geometry.length) > 10000.0
                      and sum(1 for r in requests if r.key.startswith('point:')) > 120)
    if any(f['key'].startswith('point:') for f in unplaced):
        if _is_huge_dense:
            changed_crit = {e['key'] for e in junction_font_exceptions}
            if changed_crit:
                from point_association import recover_joint_points
                requests,placed,unplaced,joint_recovery=recover_joint_points(requests,placed,unplaced,
                    obstacles,owner_branch_edges,geometry,frame.buffer(-.5*unit),clearance,unit,specs,profile,only_keys=changed_crit)
                point_recovery.extend(joint_recovery)
        else:
            from point_association import recover_joint_points
            requests,placed,unplaced,joint_recovery=recover_joint_points(requests,placed,unplaced,
                obstacles,owner_branch_edges,geometry,frame.buffer(-.5*unit),clearance,unit,specs,profile)
            point_recovery.extend(joint_recovery)
    if critical_pending_before_recovery and not any(f['key'] in critical_keys for f in unplaced) and any(
            f['key'].startswith('point:') for f in unplaced):
        requests,placed,unplaced,ordinary_recovery=recover_point_labels(requests,placed,unplaced,
            obstacles,owner_branch_edges,geometry,frame.buffer(-.5*unit),clearance,unit,owner_groups,specs,profile)
        point_recovery.extend(ordinary_recovery)
    recovered_points={p.key:p for p in placed if p.key.startswith('point:')}
    anchors={r.key:r.anchor for r in requests}
    for exception in junction_font_exceptions:
        label=recovered_points.get(exception['key'])
        exception['placed']=label is not None
        exception['center_distance_mm']=math.dist(label.center,anchors[label.key])/unit if label is not None else None
    requests,placed,owner_branch_edges,late_owner_restoration=restore_single_owner_sizes(requests,specs,placed,
        obstacles,geometry,points,point_circles,frame.buffer(-.5*unit),unit,profile,owner_groups,features)
    owner_size_restoration.extend(late_owner_restoration)
    if late_owner_restoration:
        for entity in list(model.query('LWPOLYLINE[layer=="OWNER_BRANCH"]')):model.delete_entity(entity)
        for edge in owner_branch_edges:model.add_lwpolyline(list(edge.coords),dxfattribs={'layer':'OWNER_BRANCH'})
    for source, geometry_line in zip(context_sources, display_context):
        layer = ("CONTEXT" if source is None else "SCHEMATIC_SEPARATOR"
                 if source["kind"] == "schematic_extension" else "NEIGHBOR_SEPARATOR")
        for line in line_parts(geometry_line):
            if source is not None:
                root=Point(source['anchor'])
                if root.distance(Point(line.coords[-1]))<root.distance(Point(line.coords[0])):
                    line=LineString(list(line.coords)[::-1])
            model.add_lwpolyline(list(line.coords), dxfattribs={"layer": layer})
    export_layout_input(output.with_suffix(".layout.json"), requests, obstacles,
                        frame.buffer(-0.5 * unit), scale, clearance, specs, profile)
    request_by_key = {request.key: request for request in requests}
    for failure in unplaced:
        request = request_by_key[failure["key"]]
        failure.update(text=request.text, anchor=request.anchor)
    for label in placed:
        spec = specs[label.key]
        if label.leader is not None:
            model.add_lwpolyline(list(label.leader.coords), dxfattribs={"layer": "LEADER"})
        for i, line in enumerate(spec["lines"]):
            dy = ((len(spec["lines"]) - 1) / 2 - i) * spec["height"] * 1.5
            angle = math.radians(label.rotation)
            center = (label.center[0] - dy * math.sin(angle), label.center[1] + dy * math.cos(angle))
            add_text(model, line, center, spec["height"], spec["layer"], spec["style"], label.rotation)
    parcel = field_value(main, profile, "parcel_id") or ""
    caption = {"controls": "抽稀控制点试编", "reference": "原成果表对照（内环未补编）",
               "complete": "外环沿用与内环补编"}[mode]
    if template_report:
        fill_template_values(model, template_report, main, profile, scale)
    else:
        add_text(model, "宗地图试绘 / " + caption, ((x0 + x1) / 2, y1 + 6 * unit), 4 * unit)
        add_text(model, "%s    1:%d    模型单位：米" % (parcel, scale),
                 ((x0 + x1) / 2, y0 - 4 * unit), 2.5 * unit)
    note = "原始界线完整保留；试编不作为确权成果；未排下 %d 项注记（见检查报告）" % len(unplaced)
    if not template_report:
        add_text(model, note, ((x0 + x1) / 2, y0 - 9 * unit), 2.3 * unit)
    qa_notes = ["边长未标注；编号与图式为试制约定"]
    attribute_area = field_value(main, profile, "area")
    if attribute_area is not None and abs(geometry.area - float(attribute_area)) > 0.01:
        qa_notes.append("面积属性与几何不符")
    mismatched = [p["name"] for p in points if p.get("matches_within_1mm") is False]
    if mismatched:
        qa_notes.append("参考点待核：" + ",".join(mismatched))
    if not template_report:
        add_text(model, "；".join(qa_notes),
                 ((x0 + x1) / 2, y0 - 14 * unit), 2.3 * unit, "QA")
    plot = configure_plot_layout(doc, frame, scale, profile, template_report)
    doc.set_modelspace_vport(height=210 * unit, center=((x0 + x1) / 2, (y0 + y1) / 2))
    doc.saveas(str(output))
    readback = ezdxf.readfile(str(output))
    geometry_check = verify_geometry(readback, [main])
    expected_text = [line for p in placed for line in specs[p.key]["lines"]]
    actual_text = [e.dxf.text for e in readback.modelspace().query("TEXT")]
    if not all(actual_text.count(text) >= expected_text.count(text) for text in set(expected_text)):
        raise AssertionError("DXF text read-back mismatch")
    collision_check = audit_placements(placed, obstacles, frame.buffer(-0.5 * unit), clearance, requests)
    collision_check["point_symbol_overlap_pairs"] = sum(
        math.dist(a['xy'], b['xy']) < point_radii[a['name']] + point_radii[b['name']]
        for i, a in enumerate(points) for b in points[i + 1:])
    collision_check["ring_peripheral_violations"] = sum(
        Polygon(point_ring({"part": specs[label.key]["part"], "ring": specs[label.key]["ring"]}, geometry)[2]).intersects(label.box)
        for label in placed if specs[label.key].get("peripheral") and not specs[label.key].get('inner_name_inside'))
    point_omissions = [{**item, 'font_height_mm': specs[item['key']]['height'] / unit,
                       'status': 'unresolved_local_J_exception_requires_review'}
                      for item in unplaced if item['key'].startswith('point:')]
    gx0, gy0, gx1, gy1 = geometry.bounds
    if render:
        render_dxf(output)
    return {"mode": mode, "scale": scale, "geometry_check": geometry_check,
            "template": template_report, "text_factor": text_factor, "wrap_chars": wrap_chars,
            "plot": plot,
            'point_label_policy': {'version': '20261021_no_J_leaders_balanced_A4', 'leaders': False,
                'uniform_J_font': drawing.get('uniform_J_font',False),
                'max_center_distance_mm':8.0,'normal_center_distance_mm':drawing['max_point_label_offset_mm'],
                'ordinary_exception_fraction_limit':.1,'ordinary_exception_min_font_mm':1.0,
                'minimum_font_mm': drawing['minimum_point_text_mm']},
            'point_font_retries': point_font_retries, 'point_label_omissions': point_omissions,
            'point_external_grid_recovery':point_recovery,'owner_normal_size_restoration':owner_size_restoration,
            'junction_font_exceptions':junction_font_exceptions,
            'point_symbol_policy': {'version': '20261021_tiny_holes_only',
                'mode':drawing.get('point_symbol_mode','tiny_holes'),
                'parcel_diameter_mm':point_symbols[0]['diameter_mm'] if point_symbols else None,
                'ordinary_diameter_mm': drawing['point_diameter_mm'],
                'tiny_hole_max_span_mm': drawing['tiny_hole_max_span_mm'],
                'minimum_diameter_mm': drawing['tiny_hole_min_diameter_mm'],
                'diameter_fraction': drawing['tiny_hole_diameter_fraction'],
                'enabled': drawing['tiny_hole_symbols']},
            'point_symbols': point_symbols, 'tiny_hole_symbol_exceptions': tiny_hole_exceptions,
            'map_margins_mm': {'left': (gx0 - x0) / unit, 'right': (x1 - gx1) / unit,
                               'top': (y1 - gy1) / unit, 'bottom': (gy0 - y0) / unit},
            "drawing_warnings": qa_notes,
            "neighbor_context_mode": drawing["context_mode"], "separator_count": len(context["separators"]),
            "separator_annotation_gaps": separator_gaps,
            'owner_leaders_removed_after_review': removed_owner_leaders,
            'owner_association_rechecks': association_rechecks,
            'owner_retry_after_display_cleanup': owner_cleanup_retries,
            'owner_groups':owner_groups,
            'separator_harmony_refine':harmony_refine_report,
            'separator_fragment_departure_guards': separator_guards,
            'separator_length_review': separator_length_review,
            'separator_visibility':separator_visibility,
            'separator_fragment_cleanup': separator_fragment_cleanup,
            'separator_tail_cleanup': separator_tail_cleanup,
            'final_display_separators': [{'geometry': mapping(line),
                'source': {k: mapping(v) if hasattr(v, 'geom_type') else v for k, v in source.items()} if source else None}
                for line, source in zip(display_context, context_sources)],
            'display_rule_version': '20261021_A4_balanced_clear_owners_rooted_separators',
            "owner_anchor_alternatives": anchor_changes,
            'target_owner_attempts': [item for spec in specs.values() for item in spec.get('target_owner_attempts', [])],
            "callouts_attempted": callouts, "primary_unplaced": primary_unplaced,
            'main_callouts': main_callouts,
            "pal_candidate_file": str(pal_file) if pal_file else None, "pal_seeded_requests": pal_seed_count,
            "pal_seed_centers_selected": sum(any(math.dist(label.center, center) < 1e-8 for center in
                                                    next(r.preferred_centers for r in requests if r.key == label.key))
                                             for label in placed),
            "labels_expected": len(requests), "labels_placed": len(placed), "unplaced": unplaced,
            "point_labels_expected": len(points),
            "point_labels_placed": sum(label.key.startswith("point:") for label in placed),
            "collision_check": collision_check,
            "placements": [{"key": p.key, "text": p.text, "center": p.center,
                            "font": drawing["latin_font"] if specs[p.key]["style"] == "LATIN" else drawing["cjk_font"],
                            "text_height_mm": specs[p.key]["height"] / unit,
                            "part": specs[p.key].get("part"), "ring": specs[p.key].get("ring"),
                            "peripheral": specs[p.key].get("peripheral", False),
                            "owner_anchor_point": specs[p.key].get("owner_anchor_point"),
                            'display_direction': specs[p.key].get('display_direction'),
                            'inside_corresponding_region': specs[p.key].get('inner_name_inside',False),
                            'owner_placement': specs[p.key].get('owner_placement'), 'rotation': p.rotation,
                            'departure_zone': mapping(p.departure_zone) if p.departure_zone is not None else None,
                            'main_callout': specs[p.key].get('main_callout', False),
                            'association_mode':('joint_minimum_distance' if p.key.startswith('point:') and
                                request_by_key[p.key].no_leader_distance==0 else 'local'),
                            "box": list(p.box.exterior.coords),
                            "leader": list(p.leader.coords) if p.leader is not None else None} for p in placed]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shp", type=Path, default=ROOT / "data/shp/Export_Output.shp")
    parser.add_argument("--parcel-id", help="Omit only when one source feature has a parcel ID")
    parser.add_argument("--feature-index", type=int, help="Explicit zero-based source record, including repeated IDs")
    parser.add_argument("--profile", type=Path, help="Drawing/field overrides; generic engineering profile by default")
    parser.add_argument("--reference-points", type=Path)
    parser.add_argument("--include-reference", action="store_true", help="Include the supplied sample coordinate table")
    parser.add_argument("--control-tolerance", type=float,
                        help="Metres, experimental control-point selection only, NOT a survey tolerance")
    parser.add_argument("--output", type=Path, default=ROOT / "output/template_v3")
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--no-details", action="store_true", help="Legacy compatibility flag; enlarged views are always disabled")
    parser.add_argument("--modes", nargs="+", choices=("controls", "reference", "complete"),
                        help="Optional drawing modes; reference/complete require a reference table")
    parser.add_argument("--pal", action="store_true", help="Use an isolated installed QGIS/PAL process to seed strict layout")
    parser.add_argument("--qgis-root", type=Path, default=Path("C:/softwarepro/qgis"))
    args = parser.parse_args()
    profile = load_profile(args.profile)
    features, crs = read_source(args.shp.resolve())
    if args.feature_index is not None:
        if args.parcel_id is not None or not 0 <= args.feature_index < len(features):
            parser.error("Use a valid --feature-index without --parcel-id")
        target = features[args.feature_index]
    else:
        target = choose_target(features, args.parcel_id, profile)
    args.parcel_id = str(field_value(target, profile, "parcel_id") or target["oid"])
    if args.include_reference and args.reference_points is None:
        candidates = list((ROOT / "data/dxf").glob(args.parcel_id + "*.xlsx"))
        if len(candidates) != 1:
            parser.error("Exactly one matching sample XLSX is required for --include-reference")
        args.reference_points = candidates[0]
    if args.control_tolerance is not None and (not math.isfinite(args.control_tolerance) or args.control_tolerance < 0):
        parser.error("control tolerance must be finite and nonnegative")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    scale, frame = map_frame(target["geometry"], profile)
    if args.control_tolerance is None:
        args.control_tolerance = max(profile["controls"]["tolerance_m"],
            profile["controls"]["paper_tolerance_mm"] * scale / 1000)
    context = neighbor_context(features, target, frame, scale / 1000, profile)
    locks, unresolved_junctions = junction_locks(target["geometry"], context, profile["drawing"]["adjacency_tolerance_m"])
    if not profile["controls"]["lock_neighbor_junctions"]:
        locks = {}
    raw_path = out / "01_boundary_truecoords.dxf"
    raw = new_document()
    for feature in features:
        write_rings(raw.modelspace(), feature["geometry"],
                    "PARCEL_BOUNDARY" if feature is target else "CONTEXT", feature["oid"])
    raw.saveas(str(raw_path))
    raw_check = verify_geometry(ezdxf.readfile(str(raw_path)), features)
    controls, thinning = make_control_points(target["geometry"], args.control_tolerance, locks, profile["controls"]["prefix"],
        profile['controls']['start_policy'], profile['controls']['preserve_significant_turns'], profile['controls']['significant_turn_deg'])
    control_refinement = None
    if profile['controls'].get('require_junction_points') or profile['controls'].get('corner_cluster_mm',0):
        controls, control_refinement = refine_control_points(controls, target['geometry'],
            context.get('junctions',[]), profile['controls']['corner_cluster_mm'] * scale/1000,
            profile['controls']['prefix'], profile['controls'].get('inner_numbering_direction', 'clockwise'))
        for report in thinning:
            selected = [p for p in controls if (p['part'],p['ring'])==(report['part'],report['ring'])]
            source_ring = point_ring(report,target['geometry'])[2]
            polygon = Polygon([p['xy'] for p in selected])
            original=Polygon(source_ring)
            report.update(selected_point_count=len(selected), selected_valid=polygon.is_valid,
                area_selected=polygon.area, length_selected=polygon.length,
                hausdorff_distance=source_ring.hausdorff_distance(polygon.boundary),
                area_difference=polygon.area-original.area,length_difference=polygon.length-original.length,
                topology_consistent=polygon.is_valid and polygon.exterior.is_ccw==source_ring.is_ccw,
                junction_indices=[p['vertex_index'] for p in selected if p.get('junction_required')],
                final_significant_turn_indices=[p['vertex_index'] for p in selected if p.get('retention_reason')=='significant_turn'],
                start_index=selected[0]['vertex_index'], start_reason='northwest_junction' if
                selected[0].get('junction_required') else 'northwest_corner',
                combined_candidate_valid=control_refinement['candidate_rings_valid'])
    def build_layout(points, filename, mode):
        destination = out / filename
        def score(result):
            missing_points = result["point_labels_expected"] - result["point_labels_placed"]
            # Complete village names take precedence. Local J failures remain
            # explicit exceptions; leaders/details cannot be used for J.
            missing_critical = sum(p.get('junction_required',False) and any(
                r['key']=='point:'+p['name'] for r in result['unplaced']) for p in points)
            return (missing_critical, len(result["unplaced"]) - missing_points, missing_points,
                    result["collision_check"]["point_symbol_overlap_pairs"], -result["text_factor"], result["scale"])
        next_scale = next((s for s in profile["drawing"]["scales"] if s > scale), scale)
        trials = [(scale, 1.0, None), (next_scale, 1.0, None),
                  (scale, 1.0, 8), (scale, 0.7, 8), (next_scale, 0.7, 8), (next_scale, 0.7, 12)]
        if profile['drawing']['main_callouts']:
            trials = [(scale, 1.0, None), (next_scale, 1.0, 8)]
        best, best_bytes, best_layout_bytes, selected, attempts = None, None, None, None, []
        for trial_scale, factor, chars in dict.fromkeys(trials):
            if chars == 12 and best is not None and not any(
                    item["key"].startswith("owner:") for item in best["unplaced"]):
                continue
            current = annotate(features, target, points, destination, mode, False, profile,
                               context if trial_scale == scale else None, scale_override=trial_scale,
                               text_factor=factor, wrap_chars=chars)
            attempts.append({"scale": trial_scale, "text_factor": factor, "wrap_chars": chars,
                             "unplaced": len(current["unplaced"]), "point_labels_placed": current["point_labels_placed"]})
            if best is None or score(current) < score(best):
                best, selected = current, (trial_scale, factor, chars)
                best_bytes = destination.read_bytes()
                best_layout_bytes = destination.with_suffix(".layout.json").read_bytes()
            if not current["unplaced"]:
                break
        destination.write_bytes(best_bytes)
        destination.with_suffix(".layout.json").write_bytes(best_layout_bytes)
        result = best
        if args.pal:
            pal_path = destination.with_suffix(".pal.json")
            try:
                run_pal_worker(destination.with_suffix(".layout.json"), pal_path, args.qgis_root.resolve())
                trial_scale, factor, chars = selected
                seeded = annotate(features, target, points, destination, mode, False,
                                  profile, context if trial_scale == scale else None, pal_path,
                                  scale_override=trial_scale, text_factor=factor, wrap_chars=chars)
                if score(seeded) <= score(result):
                    result = seeded
                else:
                    destination.write_bytes(best_bytes)
                    destination.with_suffix(".layout.json").write_bytes(best_layout_bytes)
                native = json.loads(pal_path.read_text(encoding="utf-8"))
                result["pal_engine"] = native["engine"]
                result["pal_native_placed"] = len(native["native_placed"])
                result["pal_strict_worker_placed"] = len(native["placed"])
            except (OSError, RuntimeError, ValueError) as error:
                result["pal_error"] = str(error)
        result["layout_attempts"] = attempts
        if not args.no_render:
            render_dxf(destination)
        return result
    if args.modes and not args.reference_points and any(m != "controls" for m in args.modes):
        parser.error("reference/complete modes require --reference-points or --include-reference")
    reports = {}
    if args.modes is None or "controls" in args.modes:
        reports["controls"] = build_layout(controls, "02_controls_trial.dxf", "controls")
    reference = []
    complete_points, complete_numbering = [], None
    if args.reference_points:
        reference = read_reference_points(args.reference_points)
        vertices = [p for _, _, _, coords in iter_rings(target["geometry"]) for p in coords]
        for point in reference:
            point["boundary_distance_m"] = target["geometry"].boundary.distance(Point(point["xy"]))
            point["nearest_vertex_distance_m"] = min(math.dist(point["xy"], v) for v in vertices)
            point["matches_within_1mm"] = point["nearest_vertex_distance_m"] <= 0.001
        if args.modes is None or "reference" in args.modes:
            reports["reference"] = build_layout(reference, "03_reference_comparison.dxf", "reference")
        complete_points, complete_numbering = merge_reference_with_hole_candidates(
            target["geometry"], reference, args.control_tolerance, profile["controls"]["prefix"],
            profile["controls"]["inner_numbering_direction"])
        if args.modes is None or "complete" in args.modes:
            reports["complete"] = build_layout(complete_points, "04_complete_trial.dxf", "complete")
    generated_dxfs = [raw_path] + [out / name for mode, name in
        (("controls", "02_controls_trial.dxf"), ("reference", "03_reference_comparison.dxf"), ("complete", "04_complete_trial.dxf"))
        if mode in reports]
    # User confirmed: one A4 main map, one scale, no supplementary views.
    for layout in reports.values():
        layout['point_names_unavailable_in_main_or_details'] = [item['key'].split(':', 1)[1]
            for item in layout['unplaced'] if item['key'].startswith('point:')]
    for dxf in generated_dxfs:
        dxf.with_suffix(".prj").write_text(crs["wkt"], encoding="utf-8")
    with (out / "control_points.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["试编点号", "部件", "环类型", "环号", "源顶点索引", "X北坐标_m", "Y东坐标_m", "来源", '保留理由', '三交必设', '支持邻宗OID'])
        for point in controls:
            writer.writerow([point["name"], point["part"], point["role"], point["ring"], point["vertex_index"],
                             point["xy"][1], point["xy"][0], point["source"], point.get('retention_reason', ''),
                             point.get('junction_required',False), point.get('support_neighbor_oids',[])])
    geometry = target["geometry"]
    report = {"source": str(args.shp.resolve()), "parcel_id": args.parcel_id, "feature_index": target["oid"], "crs": crs,
              "source_hashes": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                for p in args.shp.resolve().parent.glob(args.shp.stem + ".*")},
              "raw_geometry_check": raw_check, "geometry_area_m2": geometry.area,
              "attribute_area_m2": field_value(target, profile, "area"),
              "area_difference_m2": (geometry.area - float(field_value(target, profile, "area"))
                                     if field_value(target, profile, "area") is not None else None),
              "profile": profile,
              "neighbor_context": serializable_context(context), "unresolved_junctions": unresolved_junctions,
              "adjoining": summarize_adjoining(geometry, features, context, profile, target),
              "control_tolerance_m": args.control_tolerance, "thinning": thinning,
              'control_refinement':control_refinement,
              "complete_numbering": complete_numbering,
              "reference_points": reference, "layouts": reports,
              "limitations": ["All J numbers in controls mode are trial candidates, not surveyed point certification.",
                              "Scale-dependent candidate thinning is an engineering display setting, not a survey tolerance.",
                              "Thinning selects source vertices; full source DXF boundary is never simplified.",
                              "No automatic snapping, area correction, legal-corner classification or common-boundary repair.",
                              "No edge-length labels: reference chords differ from actual boundary paths.",
                              "Deterministic candidate search; infeasible labels are reported, not forced into overlaps.",
                              "Only the initial contact with explicitly identified own obstacles may be crossed by leaders.",
                              "CAD font substitution and formal local drawing requirements require target-CAD review."]}
    dump_json(out / "qa_report.json", report)
    if complete_numbering is not None:
        dump_json(out / "complete_numbering.json", complete_numbering)
        with (out / "complete_points.csv").open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            writer.writerow(["点号", "来源", "部件", "环类型", "环号", "源顶点索引", "X北坐标_m", "Y东坐标_m", "补编候选"])
            for point in complete_points:
                writer.writerow([point["name"], point["source"], point.get("part"), point.get("role"), point.get("ring"),
                                 point.get("vertex_index"), point["xy"][1], point["xy"][0], point["trial_candidate"]])
    dump_json(out / "drawing_profile.json", profile)
    dump_json(out / "adjoining_report.json", report["adjoining"])
    with (out / "neighbors.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["邻宗源要素", "原权利人", "显示村组名称", "关系", "共享长度_m", "间距_m", "环类型", "环号", "显示回退"])
        feature_lookup = {feature["oid"]: feature for feature in features}
        for contact in context["contacts"]:
            neighbor = feature_lookup[contact["oid"]]
            writer.writerow([contact["oid"], field_value(neighbor, profile, "owner"), boundary_owner_text(neighbor, profile),
                             contact["relation"], contact["contact_length"], contact["near_gap_m"],
                             contact["ringrole"], contact["ring"],
                             boundary_owner_text(neighbor, profile) != owner_text(neighbor, profile)])
        for region in context.get("uncovered_regions", []):
            writer.writerow(["", "", "国有土地", "unspecified_boundary", 0, "", region["ringrole"], region["ring"], True])
    with (out / "unplaced_labels.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["图面", "注记ID", "文字", "东坐标_m", "北坐标_m", "未解决原因"])
        for mode, layout in reports.items():
            for failure in layout["unplaced"]:
                writer.writerow([mode, failure["key"], failure["text"], *failure["anchor"], failure["reason"]])
    dump_json(out / "source_attributes.json", [{"oid": f["oid"], "attributes": f["attributes"]} for f in features])
    print(json.dumps({"output": str(out), "raw": raw_check,
                      "layouts": {key: {"points": value["point_labels_placed"],
                                         "expected": value["point_labels_expected"],
                                         "unplaced": len(value["unplaced"]),
                                         "collisions": value["collision_check"]} for key, value in reports.items()}},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
