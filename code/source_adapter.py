"""零 GDAL 数据兼容适配层：支持单/双 SHP、PolygonZ 压平、Excel 台账融合及深凹宗地四至校正。"""
from copy import deepcopy
import math
from pathlib import Path

from pyproj import CRS
from python_calamine import CalamineWorkbook
import shapefile
from shapely import force_2d
from shapely.geometry import LineString, Polygon, shape
from shapely.ops import unary_union

from djdcb_docx import (
    _cardinal_dir,
    _overlap_on_arc,
    _ring_step_direction,
    _ring_sub_arc,
    _segment_neighbor_owner_arc,
    _sub_arc_outward_normal,
)
from jzd_xlsx import _ordered_rings
from parcel_dataset import inspect_source
from topology_clean import (
    backfill_open_gaps_from_fallback,
    clean_neighbor_topology,
    shift_geometry_x,
    strip_degenerate_rings,
)

LEDGER_ALIASES = {
    "parcel_id": ("宗地代码", "宗地号", "ZDDM", "ZDTYBM", "宗地统一编码"),
    "reservoir_name": ("水库名称", "宗地名称", "名称", "SKMC"),
    "ownership": ("所有权人", "所有权"),
    "owner_name": ("使用权人", "权利人", "权利人名称", "QLRMC", "单位名称"),
    "owner_type": ("权利人类型", "QLRLX"),
    "owner_id_no": ("统一社会信用代码", "证件号", "权利人证件号", "证件编号"),
    "owner_address": ("通讯地址", "地址", "TXDZ"),
    "location": ("坐落", "宗地坐落", "ZL"),
    "legal_rep": ("法定代表人", "法定代表人或负责人姓名", "负责人"),
    "legal_rep_id_type": ("法人证件类型", "证件类型"),
    "legal_rep_id_no": ("法人证件编号",),
    "legal_rep_phone": ("联系电话", "电话", "DH"),
    "agent_name": ("代理人姓名", "代理人姓名_选填", "代理人"),
    "agent_id_type": ("代理人证件类型", "代理人证件类型_选填"),
    "agent_id_no": ("代理人证件编号", "代理人证件编号_选填"),
    "agent_phone": ("代理人电话", "代理人电话_选填"),
    "right_type": ("权利类型", "QLLX"),
    "right_nature": ("权利性质", "QLXZ"),
    "right_setting": ("权利设定方式",),
    "land_source_cert": ("权属来源证明", "土地权属来源证明材料", "原证号", "原不动产权证号"),
    "land_use": ("批准用途", "用途", "实际用途", "批准用途_选填"),
    "actual_use": ("实际用途", "实际用途_选填"),
    "land_use_code": ("地类编码", "地类编码_选填", "DLBM"),
    "building_footprint_m2": ("建筑占地面积", "建筑占地面积_m2", "建筑占地面积_m2_选填", "JZZDMJ"),
    "building_area_m2": ("建筑面积", "建筑面积_m2", "建筑面积_m2_选填", "JZMJ"),
    "dam_spillway_note": ("权属调查记事", "大坝及溢洪道基底说明", "基底面积说明"),
    "tfh": ("图幅号", "所在图幅号", "TFH"),
    "north": ("北至", "宗地四至_北", "ZDSZB"),
    "east": ("东至", "宗地四至_东", "ZDSZD"),
    "south": ("南至", "宗地四至_南", "ZDSZN"),
    "west": ("西至", "宗地四至_西", "ZDSZX"),
    "area_attr": ("宗地面积", "实测面积", "SCMJ", "ZDMJ", "面积M2"),
}


def _clean_str(val):
    if val is None:
        return ""
    s = str(val).strip()
    if s.lower() == "none":
        return ""
    return s


def _safe_float(val):
    if val is None or val == "":
        return None
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _to_2d(geom):
    if geom is None or geom.is_empty:
        return geom
    return force_2d(geom) if getattr(geom, "has_z", False) else geom


def inspect_neighbor_source(path, encoding="auto"):
    """读取邻宗/村组 SHP 字段与记录数，并推荐邻宗名称字段。"""
    info = inspect_source(path, encoding)
    fields = info["fields"]
    owner_cands = ("ZL", "QLRMC", "权利人", "权利人名称", "村组", "CUNZU", "名称", "MC", "SYQMC")
    suggested_owner = next((f for f in owner_cands if f in fields), None)
    info["suggested_owner"] = suggested_owner
    return info


def inspect_ledger_xlsx(path):
    """使用 python-calamine 读取属性台账 .xlsx，返回表名、列名及标准化记录。"""
    p = Path(path).resolve()
    if not p.is_file():
        raise ValueError("找不到台账 Excel 文件：" + str(p))
    wb = CalamineWorkbook.from_path(str(p))
    sheets = wb.sheet_names
    if not sheets:
        raise ValueError("台账 Excel 不含任何工作表。")
    target_sheet = next((s for s in sheets if "台账" in s), sheets[0])
    raw_rows = wb.get_sheet_by_name(target_sheet).to_python()
    if not raw_rows:
        raise ValueError(f"台账工作表「{target_sheet}」为空。")
    headers = [_clean_str(c) for c in raw_rows[0]]
    col_map = {}
    for idx, h in enumerate(headers):
        if not h:
            continue
        for std_key, aliases in LEDGER_ALIASES.items():
            if h in aliases and std_key not in col_map:
                col_map[std_key] = idx
    records = []
    for r in raw_rows[1:]:
        if not any(_clean_str(c) for c in r):
            continue
        raw_dict = {headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers)) if headers[i]}
        norm = {k: _clean_str(r[idx] if idx < len(r) else "") for k, idx in col_map.items()}
        records.append({"raw": raw_dict, "norm": norm})
    return {
        "path": str(p),
        "sheet": target_sheet,
        "sheets": sheets,
        "columns": [h for h in headers if h],
        "count": len(records),
        "records": records,
    }


def compute_robust_four_sides_with_candidates(points, main_oid, main_geom, neighbors, owner_fn, tol=0.5, context=None):
    """兼容深凹库湾的宗地四至计算，并同步返回各方向候选权重供只读质检复核。"""
    if main_geom is None or main_geom.is_empty:
        return {"north": "", "east": "", "south": "", "west": ""}, {}
    rings = _ordered_rings(points)
    if not rings:
        return {"north": "", "east": "", "south": "", "west": ""}, {}
    outer_pts = rings[0][1]
    m = len(outer_pts)
    if m < 2:
        return {"north": "", "east": "", "south": "", "west": ""}, {}

    poly = main_geom if main_geom.geom_type == "Polygon" else list(main_geom.geoms)[0]
    ring_line = LineString(poly.exterior.coords)
    step_dir = _ring_step_direction(outer_pts, ring_line)
    edge_arcs = [
        _ring_sub_arc(ring_line, tuple(outer_pts[i]["xy"]), tuple(outer_pts[(i + 1) % m]["xy"]), step_dir)
        for i in range(m)
    ]

    confirmed = []
    if context and context.get("continuous_exterior_contacts"):
        confirmed = [(c["oid"], c["contact_geometry"]) for c in context["continuous_exterior_contacts"]]
    nb_by_oid = {f.get("oid"): f for f in (neighbors or []) if f.get("oid") is not None}

    edge_owners = []
    for arc in edge_arcs:
        if confirmed:
            cov = {}
            for oid, cg in confirmed:
                ol = _overlap_on_arc(arc, cg, tol=tol)
                if ol > 1e-6:
                    feat = nb_by_oid.get(oid)
                    nm = owner_fn(feat) if feat is not None else "国有土地"
                    cov[nm] = cov.get(nm, 0.0) + ol
            nb = max(cov.items(), key=lambda kv: kv[1])[0] if cov else "国有土地"
        else:
            nb = _segment_neighbor_owner_arc(arc, main_oid, poly, neighbors, owner_fn, tol=tol)
        edge_owners.append(nb)

    minx, miny, maxx, maxy = poly.bounds
    dx_span = max(maxx - minx, 1e-6)
    dy_span = max(maxy - miny, 1e-6)

    band_votes = {"north": {}, "east": {}, "south": {}, "west": {}}
    global_votes = {"north": {}, "east": {}, "south": {}, "west": {}}
    dir_vecs = {"north": (0.0, 1.0), "east": (1.0, 0.0), "south": (0.0, -1.0), "west": (-1.0, 0.0)}

    for i, arc in enumerate(edge_arcs):
        nb = edge_owners[i] or "国有土地"
        arc_len = max(float(arc.length), 1e-6)
        mid = arc.interpolate(0.5, normalized=True)
        nx, ny = _sub_arc_outward_normal(arc, poly)
        norm_len = math.hypot(nx, ny)
        ux, uy = (nx / norm_len, ny / norm_len) if norm_len > 1e-9 else (0.0, 0.0)

        # 全局外法向兜底投票
        if norm_len > 1e-9:
            cd = _cardinal_dir(nx, ny)
            global_votes[cd][nb] = global_votes[cd].get(nb, 0.0) + arc_len

        in_band = {
            "north": mid.y >= maxy - 0.30 * dy_span,
            "south": mid.y <= miny + 0.30 * dy_span,
            "east": mid.x >= maxx - 0.30 * dx_span,
            "west": mid.x <= minx + 0.30 * dx_span,
        }
        for d, ok in in_band.items():
            if not ok:
                continue
            vx, vy = dir_vecs[d]
            dot = ux * vx + uy * vy
            if dot > 0.15 or norm_len <= 1e-9:
                weight = arc_len * max(0.3, dot)
                band_votes[d][nb] = band_votes[d].get(nb, 0.0) + weight

    result = {}
    candidates = {}
    for d in ("north", "east", "south", "west"):
        votes = band_votes[d] or global_votes[d]
        selected = max(votes.items(), key=lambda kv: kv[1])[0] if votes else "国有土地"
        result[d] = selected
        band_sorted = sorted(band_votes[d].items(), key=lambda kv: (-kv[1], kv[0]))
        global_sorted = sorted(global_votes[d].items(), key=lambda kv: (-kv[1], kv[0]))
        win_sorted = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))
        band_winner = band_sorted[0][0] if band_sorted else None
        global_winner = global_sorted[0][0] if global_sorted else None
        ambiguous = bool(
            (band_winner and global_winner and band_winner != global_winner)
            or (len(win_sorted) >= 2 and win_sorted[0][1] > 0 and win_sorted[1][1] >= 0.5 * win_sorted[0][1])
        )
        candidates[d] = {
            "selected": selected,
            "band_top": [{"neighbor": k, "weight": round(v, 2)} for k, v in band_sorted[:5]],
            "global_top": [{"neighbor": k, "length_m": round(v, 2)} for k, v in global_sorted[:5]],
            "ambiguous": ambiguous,
        }
    return result, candidates


def compute_robust_four_sides(points, main_oid, main_geom, neighbors, owner_fn, tol=0.5, context=None):
    """兼容深凹库湾的宗地四至计算：优先统计各方位外极值带 30% 区间的外侧界线长度。"""
    four_sides, _ = compute_robust_four_sides_with_candidates(
        points, main_oid, main_geom, neighbors, owner_fn, tol=tol, context=context
    )
    return four_sides


def _read_shp_records(path, encoding="auto"):
    """使用 pyshp 读取全部有效二维面记录与 PRJ 文本。"""
    p = Path(path).resolve()
    info = inspect_source(p, encoding)
    codec = info["encoding"]
    prj_text = p.with_suffix(".prj").read_text(encoding="utf-8-sig")
    CRS.from_wkt(prj_text)

    options = [codec]
    if (not encoding or str(encoding).lower() == "auto") and not p.with_suffix(".cpg").exists() and codec == "utf-8":
        options.append("gb18030")

    records = []
    for idx, cd in enumerate(options):
        try:
            records.clear()
            with shapefile.Reader(str(p), encoding=cd) as reader:
                for rec in reader.iterShapeRecords():
                    oid = rec.record.oid
                    if rec.shape.shapeType == shapefile.NULL:
                        continue
                    geom = _to_2d(shape(rec.shape.__geo_interface__))
                    if geom.is_empty or geom.geom_type not in ("Polygon", "MultiPolygon"):
                        continue
                    if not geom.is_valid:
                        repaired = geom.buffer(0)
                        if repaired.is_valid and not repaired.is_empty and repaired.geom_type in ("Polygon", "MultiPolygon"):
                            geom = repaired
                        else:
                            continue
                    records.append({"oid": oid, "geometry": geom, "attributes": rec.record.as_dict()})
            break
        except UnicodeDecodeError:
            if idx == len(options) - 1:
                raise
    return records, prj_text, info


def _geom_to_pyshp_parts(geom):
    """将 shapely Polygon / MultiPolygon 转换为 pyshp poly() 所需的环列表（外环顺时针、内环逆时针）。"""
    polys = [geom] if geom.geom_type == "Polygon" else list(geom.geoms)
    parts = []
    for poly in polys:
        if poly.is_empty or poly.area <= 1e-6:
            continue
        ext = list(poly.exterior.coords)
        # shapely exterior CCW -> 转为 CW 供 shapefile 外环
        if Polygon(ext).exterior.is_ccw:
            ext = list(reversed(ext))
        parts.append([[float(x), float(y)] for x, y in ext])
        for hole in poly.interiors:
            hcoords = list(hole.coords)
            # shapefile 内环要求 CCW
            if not Polygon(hcoords).exterior.is_ccw:
                hcoords = list(reversed(hcoords))
            parts.append([[float(x), float(y)] for x, y in hcoords])
    return parts


def _pick_attr_owner(attrs, fields):
    village = _clean_str(attrs.get(fields.get("village"))) if fields.get("village") else ""
    group = _clean_str(attrs.get(fields.get("group"))) if fields.get("group") else ""
    if village or group:
        return (village + group).strip()
    if fields.get("owner"):
        return _clean_str(attrs.get(fields["owner"]))
    return ""


def _validate_projected_crs(prj_text, label):
    """Parse WKT and verify it is a known projected metric CRS."""
    try:
        crs = CRS.from_wkt(prj_text)
    except Exception as exc:
        raise ValueError(f"{label}投影文件（.prj）无法解析：{exc}") from exc
    if not crs.is_projected or not crs.axis_info or any(
        not math.isclose(ax.unit_conversion_factor, 1.0, abs_tol=1e-10) for ax in crs.axis_info
    ):
        raise ValueError(f"{label}坐标系必须为已知的米制投影坐标系（当前：{crs.name}）；禁止在非米制坐标系下计算面积或叠加。")
    return crs


def prepare_run_dataset(config, work_root):
    """根据配置融合单/双 SHP、Excel 台账与全局默认项，返回标准化配置与扩展元数据。"""
    cfg = deepcopy(config)
    sources = cfg.get("sources") or []
    if not sources:
        return cfg, {}, {"adapted": False, "area_warnings": [], "overlap_warnings": [], "owner_overrides": []}
    if len(sources) > 1:
        raise ValueError("当前每次批量出图仅支持单一主宗地 SHP 数据源，请只保留一个主数据源。")

    src0 = sources[0]
    adapter_cfg = cfg.get("adapter") or {}
    neighbor_path = _clean_str(adapter_cfg.get("neighbor_source"))
    neighbor_enc = _clean_str(adapter_cfg.get("neighbor_encoding") or "auto")
    neighbor_owner_field = _clean_str(adapter_cfg.get("neighbor_owner_field"))
    fallback_neighbor_path = _clean_str(adapter_cfg.get("fallback_neighbor_source"))
    fallback_neighbor_enc = _clean_str(adapter_cfg.get("fallback_neighbor_encoding") or "auto")
    fallback_neighbor_owner_field = _clean_str(adapter_cfg.get("fallback_neighbor_owner_field"))
    topology_clean_mode = _clean_str(adapter_cfg.get("topology_clean_mode") or "off").lower()
    if topology_clean_mode not in ("off", "standard", "standard_with_fallback"):
        raise ValueError(f"未知的邻宗拓扑清洗模式：{topology_clean_mode}")
    topology_gap_tol_m = float(adapter_cfg.get("topology_gap_tol_m", 3.0))
    topology_hole_max_m2 = float(adapter_cfg.get("topology_hole_max_m2", 50.0))
    neighbor_crs_shift_x = float(adapter_cfg.get("neighbor_crs_shift_x", 0.0) or 0.0)
    uncovered_owner_label = _clean_str(adapter_cfg.get("uncovered_owner_label") or "国有土地") or "国有土地"
    ledger_path = _clean_str(adapter_cfg.get("ledger_path"))
    defaults = adapter_cfg.get("defaults") or {}
    owner_override_mode = _clean_str(adapter_cfg.get("owner_override_mode") or "fill_empty").lower()
    if owner_override_mode not in ("fill_empty", "force_override"):
        raise ValueError(f"未知的权利人覆写模式：{owner_override_mode}")
    area_mode = _clean_str(adapter_cfg.get("area_mode") or "geometry").lower()
    overlap_tol_m2 = float(adapter_cfg.get("overlap_clean_m2", 5.0))

    main_info = inspect_source(src0["path"], src0.get("encoding"))
    needs_adapter = bool(
        neighbor_path
        or fallback_neighbor_path
        or topology_clean_mode != "off"
        or ledger_path
        or any(_clean_str(v) for v in defaults.values())
        or main_info.get("has_z")
    )

    if not needs_adapter:
        return cfg, {}, {"adapted": False, "area_warnings": [], "overlap_warnings": [], "owner_overrides": []}

    main_records, prj_text, _ = _read_shp_records(src0["path"], src0.get("encoding") or "auto")
    main_crs = _validate_projected_crs(prj_text, "主宗地图层")
    if not main_records:
        raise ValueError("主宗地 SHP 中没有有效的面状要素。")

    # 若用户指定了 oids，依然按原始 OID 过滤需要出图的目标面（邻宗可全部保留用于接边）
    from batch_engine import parse_oids

    raw_oids = src0.get("oids")
    parsed_oids = parse_oids(raw_oids) if isinstance(raw_oids, str) else raw_oids
    selected_oids = set(parsed_oids) if parsed_oids is not None else None

    ledger_by_pid = {}
    ledger_by_name = {}
    dup_pids = []
    if ledger_path:
        ledger_info = inspect_ledger_xlsx(ledger_path)
        for rec in ledger_info["records"]:
            norm = rec["norm"]
            pid = norm.get("parcel_id", "")
            rname = norm.get("reservoir_name", "")
            if pid:
                if pid in ledger_by_pid:
                    dup_pids.append(pid)
                else:
                    ledger_by_pid[pid] = norm
            if rname and rname not in ledger_by_name:
                ledger_by_name[rname] = norm
        if dup_pids:
            unique_dups = "、".join(dict.fromkeys(dup_pids))
            raise ValueError(f"属性台账 Excel 中存在重复宗地代码（禁止静默覆盖）：{unique_dups}")

    src_fields = src0.get("fields") or {}
    work_root = Path(work_root)
    work_root.mkdir(parents=True, exist_ok=True)
    adapted_shp = work_root / "_adapter_input.shp"

    w = shapefile.Writer(str(adapted_shp), shapeType=shapefile.POLYGON, encoding="utf-8")
    w.field("ZDDM", "C", size=80)
    w.field("QLRMC", "C", size=200)
    w.field("SCMJ", "N", size=18, decimal=4)
    w.field("ZL", "C", size=200)
    w.field("TFH", "C", size=80)
    w.field("ZDSZD", "C", size=120)
    w.field("ZDSZX", "C", size=120)
    w.field("ZDSZN", "C", size=120)
    w.field("ZDSZB", "C", size=120)
    w.field("ORIG_OID", "N", size=10, decimal=0)

    target_oids = []
    meta_by_oid = {}
    area_warnings = []
    overlap_warnings = []
    owner_override_records = []
    main_geoms_all = []
    next_oid = 0

    for rec in main_records:
        orig_oid = rec["oid"]
        attrs = rec["attributes"]
        geom = rec["geometry"]
        main_geoms_all.append(geom)

        shp_pid = _clean_str(attrs.get(src_fields.get("parcel_id"))) if src_fields.get("parcel_id") else ""
        raw_name = _clean_str(attrs.get("水库名") or attrs.get("SKMC") or attrs.get("名称") or attrs.get("BZ"))
        def_pid = _clean_str(defaults.get("parcel_id"))
        raw_pid = shp_pid
        if not raw_pid and def_pid:
            raw_pid = def_pid if len(main_records) == 1 else f"{def_pid}_{orig_oid + 1:02d}"
        if not raw_pid:
            raw_pid = f"ZD{orig_oid + 1:05d}"

        # P0-4：当 SHP 已提供宗地代码时只按唯一宗地代码关联台账，禁止在代码未命中时按名称跨户串用
        if shp_pid:
            l_row = ledger_by_pid.get(shp_pid) or {}
        else:
            l_row = ledger_by_pid.get(raw_pid) or ledger_by_name.get(raw_name) or {}

        shp_owner = _pick_attr_owner(attrs, src_fields)
        ledger_owner = l_row.get("owner_name", "")
        def_owner = _clean_str(defaults.get("owner"))
        existing_owner = ledger_owner or shp_owner
        if owner_override_mode == "force_override" and def_owner:
            owner = def_owner
            owner_source = "global_force_override"
            if existing_owner and existing_owner != def_owner:
                owner_override_records.append({
                    "oid": orig_oid,
                    "parcel_id": raw_pid,
                    "previous_owner": existing_owner,
                    "applied_owner": def_owner,
                })
        else:
            if ledger_owner:
                owner = ledger_owner
                owner_source = "ledger"
            elif shp_owner:
                owner = shp_owner
                owner_source = "shp"
            elif def_owner:
                owner = def_owner
                owner_source = "global_fill_empty"
            else:
                owner = "国有土地"
                owner_source = "fallback_state"

        location = (
            l_row.get("location")
            or _clean_str(attrs.get("ZL"))
            or _clean_str(defaults.get("location"))
        )
        geom_area = round(float(geom.area), 2)
        attr_area = None
        if src_fields.get("area"):
            attr_area = _safe_float(attrs.get(src_fields["area"]))
        if attr_area is None and l_row.get("area_attr"):
            attr_area = _safe_float(l_row.get("area_attr"))

        if attr_area is not None and geom_area > 0:
            diff_pct = abs(geom_area - attr_area) / geom_area * 100.0
            if diff_pct > 1.0:
                area_warnings.append({
                    "oid": orig_oid,
                    "parcel_id": raw_pid,
                    "geom_area": geom_area,
                    "attr_area": round(attr_area, 2),
                    "diff_pct": round(diff_pct, 2),
                })

        final_area = attr_area if (area_mode == "attribute" and attr_area is not None and attr_area > 0) else geom_area

        manual_sides = {
            "east": l_row.get("east") or _clean_str(attrs.get("ZDSZD")),
            "west": l_row.get("west") or _clean_str(attrs.get("ZDSZX")),
            "south": l_row.get("south") or _clean_str(attrs.get("ZDSZN")),
            "north": l_row.get("north") or _clean_str(attrs.get("ZDSZB")),
        }

        parts = _geom_to_pyshp_parts(geom)
        if not parts:
            continue
        w.poly(parts)
        w.record(
            raw_pid[:80],
            owner[:200],
            float(final_area),
            location[:200],
            (l_row.get("tfh") or _clean_str(attrs.get("TFH")))[:80],
            manual_sides["east"][:120],
            manual_sides["west"][:120],
            manual_sides["south"][:120],
            manual_sides["north"][:120],
            int(orig_oid),
        )

        if selected_oids is None or orig_oid in selected_oids:
            target_oids.append(next_oid)

        meta_by_oid[next_oid] = {
            "orig_oid": orig_oid,
            "parcel_id": raw_pid,
            "reservoir_name": l_row.get("reservoir_name") or raw_name or raw_pid,
            "ownership": l_row.get("ownership") or _clean_str(defaults.get("ownership")),
            "owner_name": owner,
            "owner_source": owner_source,
            "owner_type": l_row.get("owner_type") or _clean_str(defaults.get("owner_type")),
            "owner_id_no": l_row.get("owner_id_no") or _clean_str(defaults.get("owner_id_no")),
            "owner_address": l_row.get("owner_address") or _clean_str(defaults.get("owner_address")) or location,
            "location": location,
            "legal_rep": l_row.get("legal_rep") or _clean_str(defaults.get("legal_rep")),
            "legal_rep_id_type": l_row.get("legal_rep_id_type") or _clean_str(defaults.get("legal_rep_id_type")),
            # P0-4：法人证件号不再回退为单位信用代码
            "legal_rep_id_no": l_row.get("legal_rep_id_no") or _clean_str(defaults.get("legal_rep_id_no")),
            "legal_rep_phone": l_row.get("legal_rep_phone") or _clean_str(defaults.get("legal_rep_phone")),
            "agent_name": l_row.get("agent_name", ""),
            "agent_id_type": l_row.get("agent_id_type", ""),
            "agent_id_no": l_row.get("agent_id_no", ""),
            "agent_phone": l_row.get("agent_phone", ""),
            "right_type": l_row.get("right_type") or _clean_str(defaults.get("right_type")),
            "right_nature": l_row.get("right_nature") or _clean_str(defaults.get("right_nature")),
            "right_setting": l_row.get("right_setting") or _clean_str(defaults.get("right_setting")),
            "land_source_cert": l_row.get("land_source_cert") or _clean_str(defaults.get("land_source_cert")),
            "land_use": l_row.get("land_use") or _clean_str(defaults.get("land_use")),
            "actual_use": l_row.get("actual_use") or l_row.get("land_use") or _clean_str(defaults.get("land_use")),
            "land_use_code": l_row.get("land_use_code") or _clean_str(defaults.get("land_use_code")),
            "building_footprint_m2": l_row.get("building_footprint_m2", ""),
            "building_area_m2": l_row.get("building_area_m2", ""),
            "dam_spillway_note": l_row.get("dam_spillway_note", ""),
            "manual_four_sides": manual_sides,
            "geom_area": geom_area,
            "attr_area": attr_area,
            "final_area": round(float(final_area), 2),
        }
        next_oid += 1

    # 附加邻宗/村组 SHP（双 SHP 模式）：严格校验坐标系一致性（P0-3），可选拓扑清洗与兜底补漏
    topology_stats = {}
    if neighbor_path:
        nb_records, nb_prj, nb_info = _read_shp_records(neighbor_path, neighbor_enc or "auto")
        nb_crs = _validate_projected_crs(nb_prj, "邻宗图层")
        if abs(neighbor_crs_shift_x) <= 1e-9 and not main_crs.equals(nb_crs):
            raise ValueError(
                f"主宗地图层坐标系（{main_crs.name}）与邻宗图层坐标系（{nb_crs.name}）不一致，"
                "请先在 GIS 中统一投影与分带后再合并（若仅差 3 度带带号，可在拓扑高级设置中配置东坐标带号平移）。"
            )
        owner_col = neighbor_owner_field or nb_info.get("suggested_owner")
        main_union = unary_union(main_geoms_all)
        prepared_nb_rows = []
        for nb in nb_records:
            nb_geom = shift_geometry_x(nb["geometry"], neighbor_crs_shift_x)
            inter = main_union.intersection(nb_geom)
            inter_area = float(inter.area) if not inter.is_empty else 0.0
            if inter_area > 1e-6:
                if inter_area <= overlap_tol_m2:
                    nb_geom = nb_geom.difference(main_union)
                else:
                    overlap_warnings.append({
                        "neighbor_oid": nb["oid"],
                        "overlap_area_m2": round(inter_area, 2),
                        "note": f"邻宗与目标宗地重叠面积 {inter_area:.2f} m² 超出容差 {overlap_tol_m2:.2f} m²，已裁切，建议人工复核接边。",
                    })
                    nb_geom = nb_geom.difference(main_union)
            nb_geom = strip_degenerate_rings(nb_geom)
            if nb_geom.is_empty or nb_geom.area <= 1e-3:
                continue
            nb_attrs = nb["attributes"]
            nb_owner = _clean_str(nb_attrs.get(owner_col)) if owner_col else ""
            if not nb_owner:
                nb_owner = _clean_str(nb_attrs.get("ZL") or nb_attrs.get("QLRMC") or nb_attrs.get("权利人")) or f"邻宗{nb['oid'] + 1}"
            nb_pid = _clean_str(nb_attrs.get("ZDDM") or nb_attrs.get("ZDTYBM")) or f"NB{nb['oid'] + 1:05d}"
            prepared_nb_rows.append({
                "ZDDM": nb_pid,
                "QLRMC": nb_owner,
                "geometry": nb_geom,
                "ORIG_OID": int(nb["oid"]),
            })

        if topology_clean_mode in ("standard", "standard_with_fallback") and prepared_nb_rows:
            prepared_nb_rows, cstats = clean_neighbor_topology(
                main_union,
                prepared_nb_rows,
                gap_tol_m=topology_gap_tol_m,
                hole_max_m2=topology_hole_max_m2,
            )
            topology_stats.update(cstats)

        if topology_clean_mode == "standard_with_fallback" and fallback_neighbor_path:
            fb_records, fb_prj, fb_info = _read_shp_records(fallback_neighbor_path, fallback_neighbor_enc or "auto")
            fb_crs = _validate_projected_crs(fb_prj, "兜底所有权底图")
            if not main_crs.equals(fb_crs):
                raise ValueError(
                    f"主宗地图层坐标系（{main_crs.name}）与兜底底图坐标系（{fb_crs.name}）不一致，无法补漏。"
                )
            fb_col = fallback_neighbor_owner_field or fb_info.get("suggested_owner")
            fb_rows = []
            for fb in fb_records:
                fg = fb["geometry"]
                if fg.is_empty or fg.area <= 1e-2:
                    continue
                fa = fb["attributes"]
                fo = _clean_str(fa.get(fb_col)) if fb_col else ""
                if not fo:
                    fo = _clean_str(fa.get("QLRMC") or fa.get("权利人") or fa.get("ZL")) or uncovered_owner_label
                fp = _clean_str(fa.get("ZDDM") or fa.get("ZDTYBM")) or f"FB{fb['oid'] + 1:05d}"
                fb_rows.append({"ZDDM": fp, "QLRMC": fo, "geometry": fg, "ORIG_OID": int(fb["oid"])})
            prepared_nb_rows, bf_stats = backfill_open_gaps_from_fallback(
                main_union,
                prepared_nb_rows,
                fb_rows,
                gap_tol_m=topology_gap_tol_m,
                hole_max_m2=topology_hole_max_m2,
            )
            topology_stats["fallback"] = bf_stats

        for row in prepared_nb_rows:
            nb_geom = strip_degenerate_rings(row["geometry"])
            if nb_geom.is_empty or nb_geom.area <= 1e-3:
                continue
            parts = _geom_to_pyshp_parts(nb_geom)
            if not parts:
                continue
            nb_owner = str(row["QLRMC"])
            nb_pid = str(row.get("ZDDM") or f"NB{next_oid + 1:05d}")
            w.poly(parts)
            w.record(
                nb_pid[:80],
                nb_owner[:200],
                round(float(nb_geom.area), 2),
                nb_owner[:200],
                "",
                "",
                "",
                "",
                "",
                int(row.get("ORIG_OID", next_oid)),
            )
            next_oid += 1

    w.close()
    adapted_shp.with_suffix(".prj").write_text(prj_text, encoding="utf-8")
    adapted_shp.with_suffix(".cpg").write_text("UTF-8", encoding="ascii")

    cfg["sources"] = [{
        "path": str(adapted_shp),
        "encoding": "utf-8",
        "oids": target_oids,
        "fields": {
            "parcel_id": "ZDDM",
            "owner": "QLRMC",
            "area": "SCMJ",
            "village": None,
            "group": None,
            "owner_id": None,
        },
    }]
    return cfg, meta_by_oid, {
        "adapted": True,
        "adapted_shp": str(adapted_shp),
        "area_warnings": area_warnings,
        "overlap_warnings": overlap_warnings,
        "owner_overrides": owner_override_records,
        "topology_clean": topology_stats,
        "target_count": len(target_oids),
    }
