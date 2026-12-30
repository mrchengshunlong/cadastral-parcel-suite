"""Preserve and position the supplied modelspace parcel-map template.

The supplied DXF has a misleading inches unit header. Its 14-unit text and
720-by-800 drawing window are treated as a 1:4000 design (3.5 mm text and
180-by-200 mm window). This is an explicit engineering parameter, not a survey
standard inferred from the DXF. Only a loaded copy is transformed; source parcel
coordinates and the source template file are never changed.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import io
import math

import ezdxf
from ezdxf.math import Matrix44
from shapely.geometry import box

_TEMPLATE_CACHE = {}


def _rectangle(entity):
    if entity.dxftype() != "LWPOLYLINE" or not entity.closed:
        return None
    points = [(float(p[0]), float(p[1])) for p in entity.get_points()]
    if len(points) == 5 and points[0] == points[-1]:
        points.pop()
    if len(points) != 4 or any(abs(p[4]) > 1e-12 for p in entity.get_points()):
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    bounds = min(xs), min(ys), max(xs), max(ys)
    rectangle = box(*bounds)
    corners = set(list(rectangle.exterior.coords)[:-1])
    return bounds if set(points) == corners and rectangle.area > 0 else None


def _read(path):
    # The supplied AC1018 file declares ANSI_936. Explicit decoding also works
    # when a caller previously selected UTF-8 for its own generated DXF files.
    return ezdxf.readfile(str(path), encoding="gbk")


def _cached_template_data(path, base_scale):
    resolved = Path(path).resolve()
    st = resolved.stat()
    key = (str(resolved), st.st_mtime_ns, st.st_size, float(base_scale))
    cached = _TEMPLATE_CACHE.get(key)
    if cached is not None:
        return cached
    raw_bytes = resolved.read_bytes()
    doc = ezdxf.readfile(str(resolved), encoding="gbk")
    doc.encoding = "gbk"
    buf = io.StringIO()
    doc.write(buf)
    dxf_text = buf.getvalue()
    rectangles = [(e, _rectangle(e)) for e in doc.modelspace()]
    rectangles = [(e, bounds) for e, bounds in rectangles if bounds]
    if len(rectangles) < 2:
        raise ValueError("Template requires nested closed rectangular drawing and outer frames")
    rectangles.sort(key=lambda item: box(*item[1]).area)
    window_entity, bounds = rectangles[0]
    outer_entity, outer_bounds = rectangles[-1]
    if not box(*outer_bounds).covers(box(*bounds)):
        raise ValueError("Template drawing window must be covered by its outer frame")
    unit = base_scale / 1000.0
    spec = {
        "path": str(resolved),
        "source_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "base_scale": base_scale,
        "base_scale_basis": "Engineering assumption: 14 CAD units = 3.5 mm; configurable",
        "source_units_header": doc.units,
        "window_handle": window_entity.dxf.handle,
        "outer_frame_handle": outer_entity.dxf.handle,
        "window_bounds": list(bounds),
        "outer_bounds": list(outer_bounds),
        "window_center": [(bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2],
        "window_mm": [(bounds[2] - bounds[0]) / unit, (bounds[3] - bounds[1]) / unit],
        "outer_mm": [(outer_bounds[2] - outer_bounds[0]) / unit,
                     (outer_bounds[3] - outer_bounds[1]) / unit],
        "template_entity_count": len(doc.modelspace()),
    }
    if len(_TEMPLATE_CACHE) > 16:
        _TEMPLATE_CACHE.clear()
    _TEMPLATE_CACHE[key] = (spec, dxf_text)
    return spec, dxf_text


def template_spec(path, base_scale=4000):
    """Return exact source frame geometry and explicit physical design sizes."""
    if not math.isfinite(base_scale) or base_scale <= 0:
        raise ValueError("Template base scale must be positive and finite")
    spec, _ = _cached_template_data(path, base_scale)
    return deepcopy(spec)


def prepare_template(path, scale, center, base_scale=4000):
    """Return (loaded/transformed DXF, window Polygon, protected boxes, report).

    All original modelspace entities remain in the returned DXF. ``center`` is
    the desired drawing-window center in projected metre coordinates. The
    returned north-arrow protected boxes must participate in map layout.
    ``report['placeholders']`` gives transformed fixed labels and positions for
    placing separate values without removing template captions.
    """
    if not math.isfinite(scale) or scale <= 0 or len(center) != 2 or not all(math.isfinite(x) for x in center):
        raise ValueError("Template scale and center must be finite, with a positive scale")
    spec_cached, dxf_text = _cached_template_data(path, base_scale)
    spec = deepcopy(spec_cached)
    doc = ezdxf.read(io.StringIO(dxf_text))
    factor = scale / base_scale
    cx, cy = spec["window_center"]
    transformation = Matrix44.chain(Matrix44.translate(-cx, -cy, 0),
                                    Matrix44.scale(factor),
                                    Matrix44.translate(center[0], center[1], 0))
    for entity in doc.modelspace():
        entity.transform(transformation)
    doc.units = ezdxf.units.M
    doc.header["$MEASUREMENT"] = 1
    doc.header["$DWGCODEPAGE"] = "ANSI_936"
    doc.encoding = "gbk"
    if "宋体" in doc.styles:
        st = doc.styles.get("宋体")
        st.dxf.font = "simsun.ttc"
        st.dxf.bigfont = ""
        try:
            st.set_extended_font_data("宋体", italic=False, bold=False)
        except Exception:
            pass
    minx, miny, maxx, maxy = spec["window_bounds"]
    frame = box((minx - cx) * factor + center[0], (miny - cy) * factor + center[1],
                (maxx - cx) * factor + center[0], (maxy - cy) * factor + center[1])
    protected, placeholders, title_block = [], {}, {}
    tb_aliases = {
        "制图者：": "制图者：",
        "制图员：": "制图者：",
        "绘图员：": "制图者：",
        "审核者：": "审核者：",
        "审核员：": "审核者：",
        "制图日期：": "制图日期：",
        "绘图日期：": "制图日期：",
        "审核日期：": "审核日期：",
    }
    for entity in doc.modelspace():
        kind = entity.dxftype()
        if kind == "TEXT":
            text = entity.dxf.text
            x, y = entity.dxf.insert.x, entity.dxf.insert.y
            height = entity.dxf.height
            if text == "北":
                protected.append(box(x - height * .25, y - height * .25,
                                     x + height * 1.25, y + height * 1.5))
            aliases = {"宗地代码：": "宗地编号：", "所在图幅号：": "地籍图号：", "土地权利人：": "权利人："}
            canonical = aliases.get(text, text)
            if canonical in ("宗地编号：", "地籍图号：", "权利人：", "宗地面积：", "1:"):
                placeholders[canonical] = {"handle": entity.dxf.handle,
                                           "label": text,
                                           "insert": [x, y], "height": height,
                                           "style": entity.dxf.style}
            else:
                tb_key = next((v for k, v in tb_aliases.items() if text.startswith(k)), None)
                if tb_key:
                    prefix_len = next(len(k) for k in tb_aliases if text.startswith(k))
                    title_block[tb_key] = {
                        "handle": entity.dxf.handle,
                        "label": text[:prefix_len],
                        "raw_text": text,
                        "insert": [x, y],
                        "height": height,
                        "style": entity.dxf.style,
                    }
                elif y < frame.bounds[1] and ("测图" in text or text.startswith("测图说明")):
                    title_block["测图说明："] = {
                        "handle": entity.dxf.handle,
                        "label": text,
                        "raw_text": text,
                        "insert": [x, y],
                        "height": height,
                        "style": entity.dxf.style,
                    }
        elif kind == "SOLID":
            points = [entity.dxf.get("vtx%d" % i) for i in range(4)]
            xs, ys = [p.x for p in points], [p.y for p in points]
            envelope = box(min(xs), min(ys), max(xs), max(ys))
            if frame.intersects(envelope):
                protected.append(envelope)
    spec.update({"scale": scale, "transform_factor": factor,
                 "center": list(center), "transformed_window_bounds": list(frame.bounds),
                 "preserved_template_entities": len(doc.modelspace()),
                 "placeholders": placeholders,
                 "title_block_placeholders": title_block,
                 "protected_bounds": [list(p.bounds) for p in protected],
                 "source_geometry_transformed": False})
    return doc, frame, protected, spec
