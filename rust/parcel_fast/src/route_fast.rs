use pyo3::prelude::*;
use pyo3::types::PyList;
use std::collections::HashSet;

use crate::geom2d::{
    seg_intersects_seg, seg_overlap_len, seg_seg_point, Aabb, Geom2D, Poly2D,
};
use crate::labeling_fast::py_to_geom2d;

fn is_simple_polyline(pts: &[(f64, f64)]) -> bool {
    if pts.len() < 2 {
        return false;
    }
    let mut total_len = 0.0;
    for w in pts.windows(2) {
        total_len += (w[1].0 - w[0].0).hypot(w[1].1 - w[0].1);
    }
    if total_len <= 1e-12 {
        return false;
    }
    if pts.len() == 2 {
        return true;
    }
    // Check non-adjacent segments do not intersect, and adjacent segments do not fold back collinearly
    for i in 0..pts.len() - 1 {
        let (ax, ay) = pts[i];
        let (bx, by) = pts[i + 1];
        for j in (i + 1)..(pts.len() - 1) {
            let (cx, cy) = pts[j];
            let (dx, dy) = pts[j + 1];
            if j == i + 1 {
                // Adjacent at B == C: forbid 180-deg foldback overlap
                if seg_overlap_len(ax, ay, bx, by, cx, cy, dx, dy) > 1e-9 {
                    return false;
                }
            } else if seg_intersects_seg(ax, ay, bx, by, cx, cy, dx, dy) {
                return false;
            }
        }
    }
    true
}

fn is_gentle_polyline(pts: &[(f64, f64)]) -> bool {
    if pts.len() < 2 {
        return false;
    }
    let mut vectors = Vec::with_capacity(pts.len() - 1);
    for w in pts.windows(2) {
        vectors.push((w[1].0 - w[0].0, w[1].1 - w[0].1));
    }
    if pts.len() == 2 && !vectors.is_empty() {
        let l = vectors[0].0.hypot(vectors[0].1);
        if l > 1e-7 && vectors[0].0.abs() >= 0.05 * l {
            return true;
        }
    }
    for &(dx, dy) in &vectors {
        if dx.abs() < 0.15 * dx.hypot(dy) {
            return false;
        }
    }
    for w in vectors.windows(2) {
        let a = w[0];
        let b = w[1];
        let la = a.0.hypot(a.1);
        let lb = b.0.hypot(b.1);
        if a.0 * b.0 + a.1 * b.1 < 0.342 * la * lb {
            return false;
        }
    }
    true
}

#[pyclass]
pub struct RustRouteScene {
    hard: Vec<Geom2D>,
    hard_aabbs: Vec<Aabb>,
    boundary_segs: Vec<((f64, f64), (f64, f64), Aabb)>,
    boundary_aabb: Aabb,
    ring_masks: Vec<Poly2D>,
}

fn collect_segs(g: &Geom2D, out: &mut Vec<((f64, f64), (f64, f64), Aabb)>) {
    match g {
        Geom2D::Line(coords, segs, _) => {
            for (i, w) in coords.windows(2).enumerate() {
                out.push((w[0], w[1], segs[i]));
            }
        }
        Geom2D::Polygon(p) => {
            for (i, w) in p.exterior.coords.windows(2).enumerate() {
                out.push((w[0], w[1], p.exterior.seg_aabbs[i]));
            }
            for h in &p.holes {
                for (i, w) in h.coords.windows(2).enumerate() {
                    out.push((w[0], w[1], h.seg_aabbs[i]));
                }
            }
        }
        Geom2D::MultiPolygon(ps, _) => {
            for p in ps {
                for (i, w) in p.exterior.coords.windows(2).enumerate() {
                    out.push((w[0], w[1], p.exterior.seg_aabbs[i]));
                }
                for h in &p.holes {
                    for (i, w) in h.coords.windows(2).enumerate() {
                        out.push((w[0], w[1], h.seg_aabbs[i]));
                    }
                }
            }
        }
        _ => {}
    }
}

#[pymethods]
impl RustRouteScene {
    #[new]
    pub fn new(
        hard_items: &Bound<'_, PyList>,
        boundary_items: &Bound<'_, PyList>,
        ring_mask_items: &Bound<'_, PyList>,
    ) -> PyResult<Self> {
        let mut hard = Vec::with_capacity(hard_items.len());
        let mut hard_aabbs = Vec::with_capacity(hard_items.len());
        for item in hard_items.iter() {
            let g = py_to_geom2d(&item)?;
            hard_aabbs.push(g.aabb());
            hard.push(g);
        }

        let mut boundary_segs = Vec::new();
        for item in boundary_items.iter() {
            let g = py_to_geom2d(&item)?;
            collect_segs(&g, &mut boundary_segs);
        }
        let mut bx0 = f64::INFINITY;
        let mut by0 = f64::INFINITY;
        let mut bx1 = f64::NEG_INFINITY;
        let mut by1 = f64::NEG_INFINITY;
        for &(_, _, ref bb) in &boundary_segs {
            bx0 = bx0.min(bb.x0);
            by0 = by0.min(bb.y0);
            bx1 = bx1.max(bb.x1);
            by1 = by1.max(bb.y1);
        }
        let boundary_aabb = if boundary_segs.is_empty() {
            Aabb { x0: 1.0, y0: 1.0, x1: 0.0, y1: 0.0 }
        } else {
            Aabb { x0: bx0, y0: by0, x1: bx1, y1: by1 }
        };

        let mut ring_masks = Vec::new();
        for item in ring_mask_items.iter() {
            match py_to_geom2d(&item)? {
                Geom2D::Polygon(p) => ring_masks.push(p),
                Geom2D::MultiPolygon(ps, _) => ring_masks.extend(ps),
                _ => {}
            }
        }

        Ok(Self {
            hard,
            hard_aabbs,
            boundary_segs,
            boundary_aabb,
            ring_masks,
        })
    }
}

/// Filter & score candidate `_route` polylines in sorted length order.
/// Returns `Vec<(option_idx, crossings, length, hit_own_indices)>` for candidates passing ALL non-own checks.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn route_filter_options(
    options: Vec<Vec<(f64, f64)>>,
    bounds_tup: &Bound<'_, PyAny>,
    text_box_tup: &Bound<'_, PyAny>,
    scene: &RustRouteScene,
    own_indices: HashSet<usize>,
    unit: f64,
    limit: f64,
    has_tree: bool,
    min_crossings: usize,
) -> PyResult<Vec<(usize, usize, f64, Vec<usize>)>> {
    let bounds_g = py_to_geom2d(bounds_tup)?;
    let text_box_g = py_to_geom2d(text_box_tup)?;
    let bounds_bb = bounds_g.aabb();
    let text_box_bb = text_box_g.aabb();

    let mut indexed: Vec<(usize, f64, Vec<(f64, f64)>)> = options
        .into_iter()
        .enumerate()
        .map(|(idx, pts)| {
            let mut len = 0.0;
            for w in pts.windows(2) {
                len += (w[1].0 - w[0].0).hypot(w[1].1 - w[0].1);
            }
            (idx, len, pts)
        })
        .collect();
    indexed.sort_by(|a, b| a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal));

    let mut out = Vec::new();
    let mut best_score: Option<(usize, f64)> = None;

    for (orig_idx, line_len, pts) in indexed {
        if line_len > limit || !is_simple_polyline(&pts) || !is_gentle_polyline(&pts) {
            continue;
        }
        let line_aabb = Aabb::from_pts(&pts);
        if !bounds_bb.covers(&line_aabb) {
            continue;
        }
        // Full polygon bounds covers check if bounds is not axis-aligned rectangle
        if let Geom2D::Polygon(ref bp) = bounds_g {
            if !bp.covers_aabb(&line_aabb) {
                // polyline could still fit inside non-axis bounds even if AABB doesn't, check endpoints + segs
                if pts.iter().any(|&(px, py)| !bp.covers_pt(px, py)) {
                    continue;
                }
            }
        }
        // Check text_box overlap length > 1e-7
        if text_box_bb.intersects(&line_aabb) {
            let mut tb_len = 0.0;
            for w in pts.windows(2) {
                let sb = Aabb::from_seg(w[0].0, w[0].1, w[1].0, w[1].1);
                tb_len += text_box_g.seg_inside_len(w[0].0, w[0].1, w[1].0, w[1].1, &sb);
                if tb_len > 1e-7 {
                    break;
                }
            }
            if tb_len > 1e-7 {
                continue;
            }
        }
        // Check boundary overlap length > 1e-7
        if !scene.boundary_segs.is_empty() && scene.boundary_aabb.intersects(&line_aabb) {
            let mut ov = 0.0;
            for w in pts.windows(2) {
                let sb = Aabb::from_seg(w[0].0, w[0].1, w[1].0, w[1].1);
                for &(c, d, ref bseg) in &scene.boundary_segs {
                    if sb.intersects(bseg) {
                        ov += seg_overlap_len(w[0].0, w[0].1, w[1].0, w[1].1, c.0, c.1, d.0, d.1);
                        if ov > 1e-7 {
                            break;
                        }
                    }
                }
                if ov > 1e-7 {
                    break;
                }
            }
            if ov > 1e-7 {
                continue;
            }
        }
        // Check ring_masks if line_len > 4 * unit
        if line_len > 4.0 * unit && !scene.ring_masks.is_empty() {
            let mut blocked_ring = false;
            for mask in &scene.ring_masks {
                if !mask.aabb.intersects(&line_aabb) {
                    continue;
                }
                let mut total_in = 0.0;
                for w in pts.windows(2) {
                    let sb = Aabb::from_seg(w[0].0, w[0].1, w[1].0, w[1].1);
                    total_in += mask.seg_inside_len(w[0].0, w[0].1, w[1].0, w[1].1, &sb);
                }
                if total_in > 4.0 * unit {
                    blocked_ring = true;
                    break;
                }
            }
            if blocked_ring {
                continue;
            }
        }
        // Check hard obstacles: fail fast on ANY non-own intersection; collect own intersections
        let mut blocked_hard = false;
        let mut hit_own = Vec::new();
        for (i, bb) in scene.hard_aabbs.iter().enumerate() {
            if !bb.intersects(&line_aabb) {
                continue;
            }
            let mut hits = false;
            for w in pts.windows(2) {
                let sb = Aabb::from_seg(w[0].0, w[0].1, w[1].0, w[1].1);
                if scene.hard[i].intersects_seg(w[0].0, w[0].1, w[1].0, w[1].1, &sb) {
                    hits = true;
                    break;
                }
            }
            if hits {
                if own_indices.contains(&i) {
                    hit_own.push(i);
                } else {
                    blocked_hard = true;
                    break;
                }
            }
        }
        if blocked_hard {
            continue;
        }

        // Count boundary crossings
        let mut cross_pts: HashSet<(i64, i64)> = HashSet::new();
        if !scene.boundary_segs.is_empty() && scene.boundary_aabb.intersects(&line_aabb) {
            for w in pts.windows(2) {
                let sb = Aabb::from_seg(w[0].0, w[0].1, w[1].0, w[1].1);
                for &(c, d, ref bseg) in &scene.boundary_segs {
                    if sb.intersects(bseg) {
                        if let Some((px, py)) = seg_seg_point(w[0].0, w[0].1, w[1].0, w[1].1, c.0, c.1, d.0, d.1) {
                            cross_pts.insert(((px * 1e7).round() as i64, (py * 1e7).round() as i64));
                        }
                    }
                }
            }
        }
        let crossings = cross_pts.len();
        out.push((orig_idx, crossings, line_len, hit_own.clone()));

        if !has_tree && hit_own.is_empty() {
            let sc = (crossings, line_len);
            if best_score.map_or(true, |b| sc < b) {
                best_score = Some(sc);
            }
            if crossings <= min_crossings {
                break;
            }
        }
    }
    Ok(out)
}
