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

struct RouteGrid {
    x0: f64,
    y0: f64,
    inv_dx: f64,
    inv_dy: f64,
    nx: usize,
    ny: usize,
    cells: Vec<Vec<u32>>,
    oversized: Vec<u32>,
}

impl RouteGrid {
    fn build(aabbs: impl Iterator<Item = Aabb>, count: usize) -> Option<Self> {
        if count <= 24 {
            return None;
        }
        let items: Vec<Aabb> = aabbs.collect();
        let mut x0 = f64::INFINITY;
        let mut y0 = f64::INFINITY;
        let mut x1 = f64::NEG_INFINITY;
        let mut y1 = f64::NEG_INFINITY;
        for bb in &items {
            if bb.x1 < bb.x0 || bb.y1 < bb.y0 {
                continue;
            }
            x0 = x0.min(bb.x0);
            y0 = y0.min(bb.y0);
            x1 = x1.max(bb.x1);
            y1 = y1.max(bb.y1);
        }
        if !x0.is_finite() {
            return None;
        }
        let nx = 24usize;
        let ny = 24usize;
        let pad = 1e-9;
        let gx0 = x0 - pad;
        let gy0 = y0 - pad;
        let inv_dx = 1.0 / ((x1 + pad) - gx0).max(1e-9);
        let inv_dy = 1.0 / ((y1 + pad) - gy0).max(1e-9);
        let mut cells = vec![Vec::new(); nx * ny];
        let mut oversized = Vec::new();
        for (idx, bb) in items.iter().enumerate() {
            if bb.x1 < bb.x0 || bb.y1 < bb.y0 {
                continue;
            }
            let cx0 = (((bb.x0 - gx0) * inv_dx) * nx as f64).floor().clamp(0.0, (nx - 1) as f64) as usize;
            let cx1 = (((bb.x1 - gx0) * inv_dx) * nx as f64).floor().clamp(0.0, (nx - 1) as f64) as usize;
            let cy0 = (((bb.y0 - gy0) * inv_dy) * ny as f64).floor().clamp(0.0, (ny - 1) as f64) as usize;
            let cy1 = (((bb.y1 - gy0) * inv_dy) * ny as f64).floor().clamp(0.0, (ny - 1) as f64) as usize;
            let span = (cx1 - cx0 + 1) * (cy1 - cy0 + 1);
            if span > 36 {
                oversized.push(idx as u32);
            } else {
                for cy in cy0..=cy1 {
                    let row = cy * nx;
                    for cx in cx0..=cx1 {
                        cells[row + cx].push(idx as u32);
                    }
                }
            }
        }
        Some(Self { x0: gx0, y0: gy0, inv_dx, inv_dy, nx, ny, cells, oversized })
    }

    #[inline]
    fn query(&self, bb: &Aabb, out: &mut Vec<u32>, seen: &mut Vec<u32>, stamp: &mut u32) {
        out.clear();
        *stamp = stamp.wrapping_add(1);
        if *stamp == 0 {
            seen.fill(0);
            *stamp = 1;
        }
        let s = *stamp;
        let cx0 = (((bb.x0 - self.x0) * self.inv_dx) * self.nx as f64).floor().clamp(0.0, (self.nx - 1) as f64) as usize;
        let cx1 = (((bb.x1 - self.x0) * self.inv_dx) * self.nx as f64).floor().clamp(0.0, (self.nx - 1) as f64) as usize;
        let cy0 = (((bb.y0 - self.y0) * self.inv_dy) * self.ny as f64).floor().clamp(0.0, (self.ny - 1) as f64) as usize;
        let cy1 = (((bb.y1 - self.y0) * self.inv_dy) * self.ny as f64).floor().clamp(0.0, (self.ny - 1) as f64) as usize;
        for &idx in &self.oversized {
            out.push(idx);
        }
        for cy in cy0..=cy1 {
            let row = cy * self.nx;
            for cx in cx0..=cx1 {
                for &idx in &self.cells[row + cx] {
                    let ui = idx as usize;
                    if seen[ui] != s {
                        seen[ui] = s;
                        out.push(idx);
                    }
                }
            }
        }
    }
}

#[pyclass]
pub struct RustRouteScene {
    hard: Vec<Geom2D>,
    hard_aabbs: Vec<Aabb>,
    hard_grid: Option<RouteGrid>,
    boundary_segs: Vec<((f64, f64), (f64, f64), Aabb)>,
    boundary_aabb: Aabb,
    boundary_grid: Option<RouteGrid>,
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

        let hard_grid = RouteGrid::build(hard_aabbs.iter().copied(), hard_aabbs.len());
        let boundary_grid = RouteGrid::build(boundary_segs.iter().map(|s| s.2), boundary_segs.len());

        Ok(Self {
            hard,
            hard_aabbs,
            hard_grid,
            boundary_segs,
            boundary_aabb,
            boundary_grid,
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
    let mut q_buf: Vec<u32> = Vec::new();
    let mut b_seen: Vec<u32> = if scene.boundary_grid.is_some() { vec![0; scene.boundary_segs.len()] } else { Vec::new() };
    let mut b_stamp: u32 = 0;
    let mut h_seen: Vec<u32> = if scene.hard_grid.is_some() { vec![0; scene.hard_aabbs.len()] } else { Vec::new() };
    let mut h_stamp: u32 = 0;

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
            if let Some(ref bgrid) = scene.boundary_grid {
                for w in pts.windows(2) {
                    let sb = Aabb::from_seg(w[0].0, w[0].1, w[1].0, w[1].1);
                    bgrid.query(&sb, &mut q_buf, &mut b_seen, &mut b_stamp);
                    for &bi in &q_buf {
                        let (c, d, ref bseg) = scene.boundary_segs[bi as usize];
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
            } else {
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
        if let Some(ref hgrid) = scene.hard_grid {
            hgrid.query(&line_aabb, &mut q_buf, &mut h_seen, &mut h_stamp);
            for &hi in &q_buf {
                let i = hi as usize;
                if !scene.hard_aabbs[i].intersects(&line_aabb) {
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
        } else {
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
        }
        if blocked_hard {
            continue;
        }

        // Count boundary crossings
        let mut cross_pts: HashSet<(i64, i64)> = HashSet::new();
        if !scene.boundary_segs.is_empty() && scene.boundary_aabb.intersects(&line_aabb) {
            if let Some(ref bgrid) = scene.boundary_grid {
                for w in pts.windows(2) {
                    let sb = Aabb::from_seg(w[0].0, w[0].1, w[1].0, w[1].1);
                    bgrid.query(&sb, &mut q_buf, &mut b_seen, &mut b_stamp);
                    for &bi in &q_buf {
                        let (c, d, ref bseg) = scene.boundary_segs[bi as usize];
                        if sb.intersects(bseg) {
                            if let Some((px, py)) = seg_seg_point(w[0].0, w[0].1, w[1].0, w[1].1, c.0, c.1, d.0, d.1) {
                                cross_pts.insert(((px * 1e7).round() as i64, (py * 1e7).round() as i64));
                            }
                        }
                    }
                }
            } else {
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
