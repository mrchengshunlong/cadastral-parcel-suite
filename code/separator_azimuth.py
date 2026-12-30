"""Draft: choose separator stub azimuth using neighbor-label seam harmony.

Intended to wrap / replace the angle search inside
``neighbors.complete_boundary_transitions`` (preferred + direction_cost),
without editing src_readonly. Pure geometry + scoring; no DXF I/O.

Typical use::

    decision = choose_separator_azimuth(
        anchor=(x, y),
        outward_normal=(nx, ny),
        preferred_source=(px, py),
        left=LabelHint(center=..., aabb=..., leader=...),
        right=LabelHint(center=..., aabb=..., name=...),
        stub_length=length,
        red_boundary=boundary_linestring,
    )
    ux, uy = decision.primary
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import acos, atan2, cos, degrees, hypot, radians, sin
from typing import Iterable, List, Optional, Sequence, Tuple

from shapely.geometry import LineString, Point, box
from shapely.geometry.base import BaseGeometry

Vec = Tuple[float, float]


def _clip(v: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return lo if v < lo else hi if v > hi else v


def _unit(dx: float, dy: float) -> Optional[Vec]:
    mag = hypot(dx, dy)
    if mag <= 1e-12:
        return None
    return (dx / mag, dy / mag)


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _angle_deg(a: Vec, b: Vec) -> float:
    return degrees(acos(_clip(_dot(a, b))))


def _bisector(a: Vec, b: Vec) -> Optional[Vec]:
    return _unit(a[0] + b[0], a[1] + b[1])


def _flip_to_halfplane(u: Vec, normal: Vec) -> Vec:
    if _dot(u, normal) >= 0:
        return u
    return (-u[0], -u[1])


def _mix(a: Vec, b: Vec, wa: float, wb: float) -> Optional[Vec]:
    return _unit(wa * a[0] + wb * b[0], wa * a[1] + wb * b[1])


@dataclass
class LabelHint:
    """One side's neighbor annotation (placed or proxy)."""

    center: Optional[Vec] = None
    aabb: Optional[BaseGeometry] = None
    leader: Optional[LineString] = None
    name: str = ""
    oid: Optional[object] = None
    is_proxy: bool = False

    def has_aim(self) -> bool:
        return self.center is not None or self.aabb is not None

    def aim_point(self) -> Optional[Vec]:
        if self.center is not None:
            return self.center
        if self.aabb is not None and not self.aabb.is_empty:
            c = self.aabb.centroid
            return (c.x, c.y)
        return None


@dataclass
class AzimuthDecision:
    primary: Vec
    alternates: List[Tuple[Vec, float]] = field(default_factory=list)
    mode: str = "source_preferred"
    score: float = 0.0
    diagnostics: dict = field(default_factory=dict)

    def ray(self, anchor: Vec, length: float) -> LineString:
        return LineString(
            [anchor, (anchor[0] + self.primary[0] * length, anchor[1] + self.primary[1] * length)]
        )


def target_azimuth(
    anchor: Vec,
    outward_normal: Vec,
    preferred_source: Vec,
    left: Optional[LabelHint],
    right: Optional[LabelHint],
) -> Tuple[Vec, str, dict]:
    """Pick the ideal unit direction before obstacle search.

    Modes:
      - seam_bisector: bisect angle between left/right aim points (outward half-plane)
      - toward_label: one side only, or same-name both sides
      - source_preferred: fall back to geometric preferred
    """
    n = _unit(*outward_normal) or (0.0, 1.0)
    pref = _unit(*preferred_source) or n
    pref = _flip_to_halfplane(pref, n)

    left = left or LabelHint()
    right = right or LabelHint()
    la, ra = left.aim_point(), right.aim_point()
    same_name = bool(left.name and right.name and left.name.strip() == right.name.strip())

    diag = {"left_aim": la, "right_aim": ra, "same_name": same_name}

    if la and ra and not same_name:
        vl = _unit(la[0] - anchor[0], la[1] - anchor[1])
        vr = _unit(ra[0] - anchor[0], ra[1] - anchor[1])
        if vl and vr:
            span = _angle_deg(vl, vr)
            diag["label_span_deg"] = span
            if 15.0 < span < 165.0:
                mid = _bisector(vl, vr)
                if mid:
                    mid = _flip_to_halfplane(mid, n)
                    # Soft blend with outward normal so stub stays readable off the red line.
                    mixed = _mix(mid, n, 0.75, 0.25) or mid
                    return mixed, "seam_bisector", diag

    # Single side or same-name: aim toward that label, keep outward.
    aim = None
    side = None
    if la and (not ra or same_name):
        aim, side = la, "left"
    elif ra and not la:
        aim, side = ra, "right"
    elif la and ra and same_name:
        # Average the two aims then outward-bias.
        aim = ((la[0] + ra[0]) / 2, (la[1] + ra[1]) / 2)
        side = "both_same"

    if aim is not None:
        toward = _unit(aim[0] - anchor[0], aim[1] - anchor[1])
        if toward:
            toward = _flip_to_halfplane(toward, n)
            mixed = _mix(toward, n, 0.65, 0.35) or toward
            diag["toward_side"] = side
            return mixed, "toward_label", diag

    return pref, "source_preferred", diag


def score_ray(
    ray: LineString,
    target: Vec,
    outward_normal: Vec,
    preferred_source: Vec,
    left: Optional[LabelHint],
    right: Optional[LabelHint],
    red_boundary: Optional[BaseGeometry],
    stub_length: float,
    extra_leaders: Sequence[LineString] = (),
    source_weight: float = 0.25,
    extra_obstacles: Sequence[BaseGeometry] = (),
    text_hard_penalty: float = 500.0,
) -> Tuple[float, dict]:
    """Lower is better. Mirrors neighbors.direction_cost spirit + label terms."""
    if ray is None or ray.is_empty or stub_length <= 1e-9:
        return 1e9, {"reason": "empty_ray"}

    end = ray.coords[-1]
    start = ray.coords[0]
    u = _unit(end[0] - start[0], end[1] - start[1])
    if u is None:
        return 1e9, {"reason": "zero_length"}

    n = _unit(*outward_normal) or (0.0, 1.0)
    if _dot(u, n) <= 0:
        return 1e6, {"reason": "inward"}

    penalties = {}
    cost = _angle_deg(u, target)
    penalties["to_target_deg"] = cost

    pref = _unit(*preferred_source)
    if pref is not None:
        src = source_weight * _angle_deg(u, _flip_to_halfplane(pref, n))
        cost += src
        penalties["to_source_deg_weighted"] = src

    # Stabbing a neighbor name AABB is the main "不融洽" signal.
    for side, hint in (("left", left), ("right", right)):
        if hint is None or hint.aabb is None or hint.aabb.is_empty:
            continue
        pad = hint.aabb.buffer(max(stub_length * 0.02, 1e-6))
        if ray.intersects(pad):
            hit = 280.0 if not hint.is_proxy else 80.0
            cost += hit
            penalties[f"stab_{side}_aabb"] = hit

    # Any other placed text (J / other owners) — soft-cost aligned with hard audit.
    # Seam chase must not outrank clearing a hard text collision.
    for i, obs in enumerate(extra_obstacles):
        if obs is None or getattr(obs, "is_empty", True):
            continue
        try:
            if ray.intersects(obs):
                cost += text_hard_penalty
                penalties[f"stab_extra_{i}"] = text_hard_penalty
        except Exception:
            continue

    # Prefer sitting in the seam: mid-point should be closer to the segment
    # between label centers than to either center alone.
    la = left.aim_point() if left else None
    ra = right.aim_point() if right else None
    if la and ra and left and right and not (
        left.name and right.name and left.name.strip() == right.name.strip()
    ):
        mid = ray.interpolate(0.5, normalized=True)
        seam = LineString([la, ra])
        d_seam = mid.distance(seam) / stub_length
        d_l = mid.distance(Point(la)) / stub_length
        d_r = mid.distance(Point(ra)) / stub_length
        if d_seam > min(d_l, d_r):
            skew = 40.0 * (d_seam - min(d_l, d_r))
            cost += skew
            penalties["seam_skew"] = skew

    leaders: List[LineString] = []
    for hint in (left, right):
        if hint is not None and hint.leader is not None and not hint.leader.is_empty:
            leaders.append(hint.leader)
    leaders.extend(extra_leaders)
    for i, leader in enumerate(leaders):
        if not ray.intersects(leader):
            continue
        # Direction of leader (first segment).
        c = list(leader.coords)
        if len(c) < 2:
            continue
        lu = _unit(c[-1][0] - c[0][0], c[-1][1] - c[0][1])
        if lu is None:
            continue
        ang = _angle_deg(u, lu)
        # Near-parallel cross is ugly; near-orthogonal is tolerable.
        if ang < 25.0 or ang > 155.0:
            cost += 60.0
            penalties[f"leader_parallel_{i}"] = 60.0
        else:
            cost += 15.0
            penalties[f"leader_cross_{i}"] = 15.0

    if red_boundary is not None and not red_boundary.is_empty:
        gaps = [
            red_boundary.distance(ray.interpolate(f, normalized=True)) / stub_length
            for f in (0.25, 0.5)
        ]
        # Stronger than stock 0.0625 / 1/12 thresholds when labels are present.
        p0 = 120.0 * max(0.0, 0.08 - gaps[0]) / 0.08
        p1 = 90.0 * max(0.0, 0.10 - gaps[1]) / 0.10
        cost += p0 + p1
        penalties["red_clearance"] = p0 + p1
        penalties["red_gaps"] = gaps

    return cost, penalties


def choose_separator_azimuth(
    anchor: Vec,
    outward_normal: Vec,
    preferred_source: Vec,
    left: Optional[LabelHint] = None,
    right: Optional[LabelHint] = None,
    stub_length: float = 1.0,
    red_boundary: Optional[BaseGeometry] = None,
    extra_leaders: Sequence[LineString] = (),
    clear_fn=None,
    angle_step_deg: float = 5.0,
    max_offset_deg: float = 180.0,
    source_weight: float = 0.25,
    extra_obstacles: Sequence[BaseGeometry] = (),
) -> AzimuthDecision:
    """Search offsets around the label-aware target; return best clear ray direction.

    ``clear_fn(ray: LineString) -> bool`` should encode stock hard filters
    (frame, core, other roots, unrelated neighbors). If None, only half-plane
    and scoring apply (for unit tests).
    """
    target, mode, diag = target_azimuth(
        anchor, outward_normal, preferred_source, left, right
    )
    # Proxies: trust source a bit more.
    if (left and left.is_proxy) or (right and right.is_proxy):
        source_weight = max(source_weight, 0.4)

    target_angle = atan2(target[1], target[0])
    choices: List[Tuple[float, Vec, dict]] = []
    step = max(1.0, angle_step_deg)
    offsets = [0.0]
    o = step
    while o <= max_offset_deg + 1e-9:
        offsets.extend((o, -o))
        o += step

    for offset in offsets:
        ang = target_angle + radians(offset)
        u = (cos(ang), sin(ang))
        ray = LineString(
            [
                anchor,
                (anchor[0] + u[0] * stub_length, anchor[1] + u[1] * stub_length),
            ]
        )
        if clear_fn is not None and not clear_fn(ray):
            continue
        cost, penalties = score_ray(
            ray,
            target,
            outward_normal,
            preferred_source,
            left,
            right,
            red_boundary,
            stub_length,
            extra_leaders=extra_leaders,
            source_weight=source_weight,
            extra_obstacles=extra_obstacles,
        )
        # Small preference for staying near target (offset already in to_target).
        cost += abs(offset) * 0.05
        penalties["offset_deg"] = offset
        choices.append((cost, u, penalties))

    if not choices:
        # Fallback: re-scan around the stock preferred angle (full offsets).
        # Harmony only reorders; it must not extinguish all clear rays.
        pref_u = _unit(*preferred_source) or target
        pref_angle = atan2(pref_u[1], pref_u[0])
        for offset in offsets:
            ang = pref_angle + radians(offset)
            u = (cos(ang), sin(ang))
            ray = LineString(
                [
                    anchor,
                    (anchor[0] + u[0] * stub_length, anchor[1] + u[1] * stub_length),
                ]
            )
            if clear_fn is not None and not clear_fn(ray):
                continue
            cost, penalties = score_ray(
                ray,
                target,
                outward_normal,
                preferred_source,
                left,
                right,
                red_boundary,
                stub_length,
                extra_leaders=extra_leaders,
                source_weight=source_weight,
                extra_obstacles=extra_obstacles,
            )
            cost += abs(offset) * 0.05
            penalties["offset_deg"] = offset
            penalties["fallback"] = "preferred_scan"
            choices.append((cost, u, penalties))
        diag = {**diag, "harmony_clear_miss": True, "fallback": "preferred_scan"}

    if not choices:
        # Truly no clear ray in either scan.
        pref_u = _unit(*preferred_source) or target
        return AzimuthDecision(
            primary=pref_u,
            alternates=[],
            mode=mode,
            score=1e9,
            diagnostics={**diag, "unresolved": True},
        )

    choices.sort(key=lambda item: item[0])
    best_cost, best_u, best_pen = choices[0]
    alts = [(u, c) for c, u, _ in choices[1:6]]
    return AzimuthDecision(
        primary=best_u,
        alternates=alts,
        mode=mode,
        score=best_cost,
        diagnostics={**diag, "penalties": best_pen, "n_clear": len(choices)},
    )


def aabb_from_center_size(center: Vec, width: float, height: float) -> BaseGeometry:
    """Convenience for tests / proxy boxes around a text center."""
    cx, cy = center
    return box(cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2)


def demo_stabbing_case() -> AzimuthDecision:
    """Synthetic stand-in for map 15 / J74: source points into a label AABB."""
    anchor = (0.0, 0.0)
    outward = (-1.0, 0.0)
    preferred = (-1.0, 0.0)  # pure west — into the label
    left = LabelHint(
        center=(-8.0, 0.0),
        aabb=aabb_from_center_size((-8.0, 0.0), 6.0, 4.0),
        name="丘陵社区第二村民小组",
    )
    right = LabelHint(
        center=(-6.0, 6.0),
        aabb=aabb_from_center_size((-6.0, 6.0), 6.0, 3.0),
        name="丘陵社区第一村民小组",
    )
    return choose_separator_azimuth(
        anchor,
        outward,
        preferred,
        left=left,
        right=right,
        stub_length=5.0,
        red_boundary=LineString([(0, -10), (0, 10)]),
        angle_step_deg=5.0,
    )


if __name__ == "__main__":
    d = demo_stabbing_case()
    print("mode=", d.mode, "primary=", d.primary, "score=", round(d.score, 2))
    print("diagnostics=", d.diagnostics)
