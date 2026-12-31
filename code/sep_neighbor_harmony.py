"""Draft interface: couple separator stubs with owner_groups label layout.

This module does NOT patch src_readonly. It sketches the functions a future
fork would call from ``shp_to_dxf`` after neighbor context is built and again
after owner labels are placed.

Dependency (same folder)::

    from separator_azimuth import LabelHint, choose_separator_azimuth, AzimuthDecision
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import hypot
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import substring

from separator_azimuth import AzimuthDecision, LabelHint, choose_separator_azimuth, score_ray, target_azimuth

Vec = Tuple[float, float]


@dataclass
class TransitionSite:
    """One ownership-change anchor that needs an independent display stub."""

    index: int
    anchor: Vec
    neighbor_oids: Tuple[Optional[Any], Optional[Any]]
    preferred_source: Vec
    outward_normal: Vec
    stub_length: float
    includes_uncovered_sector: bool = False
    source_record: Optional[dict] = None


@dataclass
class HarmonyReport:
    refined: List[dict] = field(default_factory=list)
    skipped: List[dict] = field(default_factory=list)
    provisional: List[dict] = field(default_factory=list)


def outward_normal_at(anchor: Vec, red_boundary: BaseGeometry, shells: BaseGeometry) -> Vec:
    """Approximate outward unit normal: from local boundary toward outside of shells."""
    p = Point(anchor)
    # Nearest point on boundary; use a small ring sample for tangent.
    # Fallback: vector from shell centroid through anchor.
    try:
        # Project onto boundary and take a short chord.
        if hasattr(red_boundary, "project") and hasattr(red_boundary, "interpolate"):
            s = red_boundary.project(p)
            a = red_boundary.interpolate(max(0.0, s - 0.5))
            b = red_boundary.interpolate(min(red_boundary.length, s + 0.5))
            tx, ty = b.x - a.x, b.y - a.y
            mag = hypot(tx, ty)
            if mag > 1e-9:
                # Left normal of tangent; flip if it points into the shell.
                nx, ny = -ty / mag, tx / mag
                probe = Point(anchor[0] + nx * 0.2, anchor[1] + ny * 0.2)
                if shells.covers(probe) or shells.contains(probe):
                    nx, ny = -nx, -ny
                return (nx, ny)
    except Exception:
        pass
    c = shells.centroid
    u = (anchor[0] - c.x, anchor[1] - c.y)
    mag = hypot(*u)
    return (u[0] / mag, u[1] / mag) if mag > 1e-9 else (0.0, 1.0)


def preferred_from_separator_geometry(geom: BaseGeometry, anchor: Vec) -> Vec:
    """Stock-like preferred: direction of the source branch leaving the anchor."""
    if geom is None or geom.is_empty:
        return (0.0, 1.0)
    p = Point(anchor)
    # Use farthest endpoint from anchor among lines.
    coords: List[Vec] = []
    lines = []
    if geom.geom_type == "LineString":
        lines = [geom]
    elif hasattr(geom, "geoms"):
        lines = [g for g in geom.geoms if g.geom_type == "LineString"]
    for line in lines:
        coords.extend(line.coords)
    if not coords:
        return (0.0, 1.0)
    far = max(coords, key=lambda xy: hypot(xy[0] - anchor[0], xy[1] - anchor[1]))
    u = (far[0] - anchor[0], far[1] - anchor[1])
    mag = hypot(*u)
    return (u[0] / mag, u[1] / mag) if mag > 1e-9 else (0.0, 1.0)


def proxy_label_from_contact(
    neighbor: Mapping[str, Any],
    anchor: Vec,
    outward_normal: Vec,
    offset: float,
) -> LabelHint:
    """Build a weak aim point before real text is placed.

    Uses neighbor polygon centroid blended with an outward offset from the
    anchor so the aim stays on the exterior side of the red line.
    """
    geom = neighbor.get("geometry")
    name = ""
    if neighbor.get("owner_key"):
        name = str(neighbor["owner_key"])
    elif neighbor.get("attributes"):
        name = str(neighbor["attributes"].get("QLRMC") or "")
    cx = cy = None
    if geom is not None and not geom.is_empty:
        c = geom.centroid
        cx, cy = c.x, c.y
    ox = anchor[0] + outward_normal[0] * offset
    oy = anchor[1] + outward_normal[1] * offset
    if cx is None:
        center = (ox, oy)
    else:
        center = (0.4 * cx + 0.6 * ox, 0.4 * cy + 0.6 * oy)
    return LabelHint(center=center, name=name, oid=neighbor.get("oid"), is_proxy=True)


def hints_from_placed_labels(
    oids: Tuple[Optional[Any], Optional[Any]],
    placed_by_oid: Mapping[Any, Mapping[str, Any]],
    uncovered_name: str = "国有土地",
    anchor=None,
) -> Tuple[LabelHint, LabelHint]:
    """Map left/right oids to LabelHint using post-layout owner annotations.

    Expected placed record keys (flexible):
      center | position | text_center
      aabb | box | polygon
      leader | leader_geometry
      name | text | owner
    """

    def one(oid: Optional[Any]) -> LabelHint:
        if oid is None and oid not in placed_by_oid:
            return LabelHint(name=uncovered_name, is_proxy=False)
        rec = placed_by_oid.get(oid)
        if not rec:
            return LabelHint(oid=oid, name=uncovered_name if oid is None else "", is_proxy=True)
        if isinstance(rec,list):
            rec=min(rec,key=lambda r:Point(r["center"]).distance(Point(anchor)))
        center = rec.get("center") or rec.get("position") or rec.get("text_center")
        if center is not None and hasattr(center, "x"):
            center = (center.x, center.y)
        aabb = rec.get("aabb") or rec.get("box") or rec.get("polygon") or rec.get("text_box")
        leader = rec.get("leader") or rec.get("leader_geometry")
        name = str(rec.get("name") or rec.get("text") or rec.get("owner") or "")
        return LabelHint(
            center=tuple(center) if center is not None else None,
            aabb=aabb,
            leader=leader,
            name=name,
            oid=oid,
            is_proxy=False,
        )

    return one(oids[0]), one(oids[1])


def sites_from_context(
    context: Mapping[str, Any],
    shells: BaseGeometry,
    red_boundary: BaseGeometry,
    stub_length: float,
) -> List[TransitionSite]:
    """Collect independent_display_stub separators as refine sites."""
    sites: List[TransitionSite] = []
    for i, sep in enumerate(context.get("separators") or []):
        if not sep.get("independent_display_stub") and sep.get("kind") not in (
            "schematic_extension",
            "shared_separator",
        ):
            continue
        if not sep.get("transition_required") and not sep.get("independent_display_stub"):
            continue
        anchor = sep.get("anchor") or sep.get("source_anchor")
        if not anchor:
            continue
        anchor_t = (float(anchor[0]), float(anchor[1]))
        oids = tuple(sep.get("neighbor_oids") or (None, None))
        if len(oids) == 1:
            oids = (oids[0], None)
        preferred = preferred_from_separator_geometry(sep.get("geometry"), anchor_t)
        normal = outward_normal_at(anchor_t, red_boundary, shells)
        sites.append(
            TransitionSite(
                index=i,
                anchor=anchor_t,
                neighbor_oids=(oids[0] if len(oids) > 0 else None, oids[1] if len(oids) > 1 else None),
                preferred_source=preferred,
                outward_normal=normal,
                stub_length=float(sep.get("stub_length") or stub_length),
                includes_uncovered_sector=bool(sep.get("includes_uncovered_sector")),
                source_record=sep,
            )
        )
    return sites


def provisional_azimuths(
    sites: Sequence[TransitionSite],
    neighbors_by_oid: Mapping[Any, Mapping[str, Any]],
    red_boundary: BaseGeometry,
    clear_fn=None,
    proxy_offset: Optional[float] = None,
) -> HarmonyReport:
    """Stage A: aim with proxy labels (no real text yet).

    Returns geometries the caller may write onto ``separator['geometry']``
    with method tag ``.../neighbor_harmony_provisional``.
    """
    report = HarmonyReport()
    for site in sites:
        off = proxy_offset if proxy_offset is not None else site.stub_length * 0.8
        left_oid, right_oid = site.neighbor_oids
        left = (
            proxy_label_from_contact(neighbors_by_oid[left_oid], site.anchor, site.outward_normal, off)
            if left_oid in neighbors_by_oid
            else LabelHint(name="国有土地", center=(
                site.anchor[0] + site.outward_normal[0] * off,
                site.anchor[1] + site.outward_normal[1] * off,
            ), is_proxy=True)
        )
        right = (
            proxy_label_from_contact(neighbors_by_oid[right_oid], site.anchor, site.outward_normal, off)
            if right_oid in neighbors_by_oid
            else LabelHint(name="国有土地", center=(
                site.anchor[0] + site.outward_normal[0] * off * 0.7
                + site.outward_normal[1] * off * 0.3,
                site.anchor[1] + site.outward_normal[1] * off * 0.7
                - site.outward_normal[0] * off * 0.3,
            ), is_proxy=True)
        )
        if site.includes_uncovered_sector and left_oid is None:
            left = LabelHint(name="国有土地", center=left.center, is_proxy=True)
        if site.includes_uncovered_sector and right_oid is None:
            right = LabelHint(name="国有土地", center=right.center, is_proxy=True)

        decision = choose_separator_azimuth(
            site.anchor,
            site.outward_normal,
            site.preferred_source,
            left=left,
            right=right,
            stub_length=site.stub_length,
            red_boundary=red_boundary,
            clear_fn=clear_fn,
            source_weight=0.45,
        )
        report.provisional.append(
            {
                "separator_index": site.index,
                "mode": decision.mode,
                "primary": decision.primary,
                "score": decision.score,
                "geometry": decision.ray(site.anchor, site.stub_length),
                "diagnostics": decision.diagnostics,
                "method_suffix": "neighbor_harmony_provisional",
            }
        )
    return report




def divider_tail_is_readable(line, other_lines, unit):
    """Keep the distal 60% clear of visually doubled neighboring dividers."""
    tail=substring(line,.4*line.length,line.length)
    root=Point(line.coords[0])
    return all(tail.distance(other)>=.8*unit for other in other_lines
               if other.distance(root)>1e-7)


_INTERIOR_BUFFER_CACHE: dict[int, tuple[object, object, object]] = {}


def _clear_interior_cache():
    _INTERIOR_BUFFER_CACHE.clear()


try:
    from rust_accel import HAS_RUST as _HAS_RUST, get_rust_geom as _get_rust_geom, register_cache_clearer as _reg_clear
    _reg_clear(_clear_interior_cache)
except Exception:
    _HAS_RUST = False
    _get_rust_geom = None


def stub_passes_audit(ray: LineString, anchor: Vec, parcel_boundary: BaseGeometry,
                      parcel_geom: Optional[BaseGeometry] = None,
                      root_tol: float = 0.02) -> bool:
    """Mirror batch_engine hard checks: simple, no fold-back onto red line, not into parcel."""
    if ray is None or ray.is_empty or not getattr(ray, "is_simple", True):
        return False
    root = Point(anchor)
    try:
        hit = ray.intersection(parcel_boundary)
        if not hit.is_empty and not hit.difference(root.buffer(root_tol)).is_empty:
            return False
    except Exception:
        return False
    if parcel_geom is not None:
        try:
            pid = id(parcel_geom)
            cached = _INTERIOR_BUFFER_CACHE.get(pid)
            if cached is not None and cached[0] is parcel_geom:
                interior, core_rg = cached[1], cached[2]
            else:
                interior = parcel_geom.buffer(-0.002)
                core_rg = _get_rust_geom(interior) if (_HAS_RUST and _get_rust_geom is not None and not interior.is_empty) else None
                if len(_INTERIOR_BUFFER_CACHE) > 16:
                    _INTERIOR_BUFFER_CACHE.clear()
                _INTERIOR_BUFFER_CACHE[pid] = (parcel_geom, interior, core_rg)
            if not interior.is_empty:
                if core_rg is not None:
                    cs = ray.coords
                    for i in range(len(cs) - 1):
                        if not core_rg.seg_clear(cs[i][0], cs[i][1], cs[i + 1][0], cs[i + 1][1], 1e-7):
                            return False
                elif ray.intersection(interior).length > 1e-7:
                    return False
        except Exception:
            return False
    return True


def refine_azimuths_with_labels(
    sites: Sequence[TransitionSite],
    placed_by_oid: Mapping[Any, Mapping[str, Any]],
    red_boundary: BaseGeometry,
    clear_fn=None,
    improve_threshold: float = 40.0,
    extra_leaders: Sequence[LineString] = (),
    parcel_geom: Optional[BaseGeometry] = None,
    extra_obstacles: Sequence[BaseGeometry] = (),
    length_factors: Sequence[float] = (1.0,),
) -> HarmonyReport:
    """Stage B: after owner labels exist, re-score and optionally replace stub.

    A replacement is accepted when:
      - decision is resolved (has at least one clear ray under clear_fn);
      - stub does not fold back onto the red boundary / enter the parcel;
      - AND either baseline itself fails clear_fn / is unresolved (hard
        clearance rescue: any clear alternative wins), OR the new score
        beats baseline by ``improve_threshold``.
    Length factors shorten the stub when the full length cannot clear text.
    On any failure the original stub is kept (row goes to skipped).
    """
    report = HarmonyReport()
    factors = tuple(length_factors) or (1.0,)
    for site in sites:
        left, right = hints_from_placed_labels(site.neighbor_oids, placed_by_oid,anchor=site.anchor)
        # Compare against the actual displayed stroke, not a new ray aimed at
        # the label target. Otherwise a poor existing direction can be retained.
        existing=(site.source_record or {}).get("geometry")
        if existing is None or existing.is_empty:
            existing=LineString([site.anchor,(site.anchor[0]+site.preferred_source[0]*site.stub_length,
                                             site.anchor[1]+site.preferred_source[1]*site.stub_length)])
        target,mode,diag=target_azimuth(site.anchor,site.outward_normal,site.preferred_source,left,right)
        baseline,stock_pens=score_ray(existing,target,site.outward_normal,site.preferred_source,left,right,
            red_boundary,site.stub_length,extra_leaders=extra_leaders,extra_obstacles=extra_obstacles)
        baseline_clear=(clear_fn is None or clear_fn(existing)) and baseline<1e9
        current=AzimuthDecision(primary=site.preferred_source,mode=mode,score=baseline,
            diagnostics={**diag,"penalties":stock_pens,"unresolved":not baseline_clear})
        baseline_stabs_text = any(
            k.startswith("stab_") for k in stock_pens
        )
        # When hard clear fails or text is stabbed, rescue with threshold 0.
        effective_threshold = (
            0.0 if (not baseline_clear or baseline_stabs_text) else improve_threshold
        )

        decision = None
        used_length = site.stub_length
        for factor in factors:
            length = site.stub_length * float(factor)
            if length <= 1e-9:
                continue
            cand = choose_separator_azimuth(
                site.anchor,
                site.outward_normal,
                site.preferred_source,
                left=left,
                right=right,
                stub_length=length,
                red_boundary=red_boundary,
                extra_leaders=extra_leaders,
                clear_fn=clear_fn,
                extra_obstacles=extra_obstacles,
                source_weight=0.15,
            )
            if cand.diagnostics.get("unresolved") or cand.score >= 1e9:
                continue
            if decision is None or cand.score < decision.score:
                decision = cand
                used_length = length
            # Prefer a full-length clear ray when scores are close.
            if factor >= 0.999 and cand.score < 1e9:
                break
        if decision is None:
            report.skipped.append({
                "separator_index": site.index,
                "mode": current.mode,
                "score": baseline,
                "baseline_score": baseline,
                "accepted": False,
                "reason": "no_clear_ray_any_length",
                "baseline_clear": baseline_clear,
                "baseline_stabs_text": baseline_stabs_text,
            })
            continue

        row = {
            "separator_index": site.index,
            "mode": decision.mode,
            "primary": decision.primary,
            "score": decision.score,
            "baseline_score": baseline,
            "diagnostics": decision.diagnostics,
            "left_name": left.name,
            "right_name": right.name,
            "stub_length_used": used_length,
            "effective_threshold": effective_threshold,
            "baseline_clear": baseline_clear,
            "baseline_stabs_text": baseline_stabs_text,
        }
        accept = (
            decision.score + effective_threshold < baseline
            or (not baseline_clear)
            or baseline_stabs_text
        ) and not decision.diagnostics.get("unresolved") and decision.score < 1e9
        # If baseline already clear and no text stab, still require improvement.
        if baseline_clear and not baseline_stabs_text:
            accept = (
                decision.score + improve_threshold < baseline
                and not decision.diagnostics.get("unresolved")
                and decision.score < 1e9
            )
        if accept:
            new_ray = decision.ray(site.anchor, used_length)
            if clear_fn is not None and not clear_fn(new_ray):
                row["accepted"] = False
                row["reason"] = "clear_fn_rejected"
                report.skipped.append(row)
                continue
            if not stub_passes_audit(new_ray, site.anchor, red_boundary, parcel_geom):
                row["accepted"] = False
                row["reason"] = "foldback_or_into_parcel"
                report.skipped.append(row)
                continue
            row["geometry"] = new_ray
            row["method_suffix"] = "neighbor_harmony_refined"
            row["accepted"] = True
            report.refined.append(row)
        else:
            row["accepted"] = False
            row["reason"] = "insufficient_improvement_or_unresolved"
            report.skipped.append(row)
    return report


def apply_report_to_separators(
    separators: List[dict],
    report: HarmonyReport,
    use: str = "refined",
) -> List[dict]:
    """Return a shallow-copied separator list with accepted geometries replaced.

    ``use``: 'refined' | 'provisional'
    Does not mutate the caller's dicts in place beyond the copy.
    """
    updates = {row["separator_index"]: row for row in (
        report.refined if use == "refined" else report.provisional
    ) if row.get("geometry") is not None and row.get("accepted", True)}
    out = []
    for i, sep in enumerate(separators):
        if i not in updates:
            out.append(sep)
            continue
        row = updates[i]
        new_sep = dict(sep)
        new_sep["geometry"] = row["geometry"]
        new_sep["harmony_mode"] = row.get("mode")
        new_sep["harmony_score"] = row.get("score")
        method = str(sep.get("method") or "")
        suffix = row.get("method_suffix") or "neighbor_harmony"
        new_sep["method"] = method + ("/" if method else "") + suffix
        out.append(new_sep)
    return out


# ---------------------------------------------------------------------------
# Hook sketch (documentation as code) — call sites for a future fork
# ---------------------------------------------------------------------------

def hook_sketch_shp_to_dxf() -> str:
    """Return a comment block describing where to call this module.

    Real integration belongs in a *copy* of shp_to_dxf / neighbors, not in
    src_readonly. See ../CODE_HOOK.md.
    """
    return '''
# After: context = build_neighbor_context(...)
#   sites = sites_from_context(context, shells, geometry.boundary, stub_length)
#   prov = provisional_azimuths(sites, {n["oid"]: n for n in neighbors}, geometry.boundary, clear_fn=...)
#   context["separators"] = apply_report_to_separators(context["separators"], prov, use="provisional")
#
# After: placed owner labels / consolidate_owner_labels(...)
#   placed_by_oid = {spec["oid"]: {"center": label.position, "aabb": label.box,
#                                   "leader": label.leader, "name": label.text}
#                    for ...}
#   report = refine_azimuths_with_labels(sites, placed_by_oid, geometry.boundary, clear_fn=...,
#                                        extra_leaders=[p.leader for p in placed if p.leader])
#   display_context = apply_report_to_separators(display_context_as_sources, report, use="refined")
#   # then existing layout_with_separator_gaps / trim_winding_separator_tails
'''
