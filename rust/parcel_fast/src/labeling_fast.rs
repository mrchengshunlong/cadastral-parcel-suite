use pyo3::prelude::*;
use pyo3::types::PyTuple;
use std::collections::HashSet;
use std::sync::{Arc, OnceLock};

use crate::geom2d::{seg_aabb_dist_sq, seg_intersects_seg, seg_seg_dist_sq, Aabb, Geom2D, Poly2D};

pub fn py_to_geom2d(obj: &Bound<'_, PyAny>) -> PyResult<Geom2D> {
    let tup = obj.downcast::<PyTuple>()?;
    let kind: String = tup.get_item(0)?.extract()?;
    match kind.as_str() {
        "poly" => {
            let ext: Vec<(f64, f64)> = tup.get_item(1)?.extract()?;
            let holes: Vec<Vec<(f64, f64)>> = tup.get_item(2)?.extract()?;
            if ext.len() < 3 {
                return Ok(Geom2D::Empty);
            }
            Ok(Geom2D::Polygon(Poly2D::new(ext, holes)))
        }
        "multi" => {
            let parts_py = tup.get_item(1)?;
            let mut polys = Vec::new();
            let mut x0 = f64::INFINITY;
            let mut y0 = f64::INFINITY;
            let mut x1 = f64::NEG_INFINITY;
            let mut y1 = f64::NEG_INFINITY;
            for item in parts_py.iter()? {
                let pt = item?.downcast_into::<PyTuple>()?;
                let ext: Vec<(f64, f64)> = pt.get_item(0)?.extract()?;
                let holes: Vec<Vec<(f64, f64)>> = pt.get_item(1)?.extract()?;
                if ext.len() >= 3 {
                    let p = Poly2D::new(ext, holes);
                    x0 = x0.min(p.aabb.x0);
                    y0 = y0.min(p.aabb.y0);
                    x1 = x1.max(p.aabb.x1);
                    y1 = y1.max(p.aabb.y1);
                    polys.push(p);
                }
            }
            if polys.is_empty() {
                Ok(Geom2D::Empty)
            } else {
                Ok(Geom2D::MultiPolygon(polys, Aabb { x0, y0, x1, y1 }))
            }
        }
        "line" => {
            let coords: Vec<(f64, f64)> = tup.get_item(1)?.extract()?;
            if coords.len() < 2 {
                return Ok(Geom2D::Empty);
            }
            let aabb = Aabb::from_pts(&coords);
            let mut segs = Vec::with_capacity(coords.len() - 1);
            for w in coords.windows(2) {
                segs.push(Aabb::from_seg(w[0].0, w[0].1, w[1].0, w[1].1));
            }
            Ok(Geom2D::Line(coords, segs, aabb))
        }
        "point" => {
            let x: f64 = tup.get_item(1)?.extract()?;
            let y: f64 = tup.get_item(2)?.extract()?;
            Ok(Geom2D::Point(x, y))
        }
        _ => Ok(Geom2D::Empty),
    }
}

struct RingArcCache {
    coords: Vec<(f64, f64)>,
    cum: Vec<f64>,
    total_len: f64,
    poly_only_ext: Poly2D,
}

fn build_ring_arc_cache(geom: &Geom2D) -> Option<RingArcCache> {
    let raw: &[(f64, f64)] = match geom {
        Geom2D::Polygon(p) => &p.exterior.coords,
        Geom2D::Line(coords, _, _) => coords,
        _ => return None,
    };
    if raw.len() < 3 {
        return None;
    }
    let mut coords = raw.to_vec();
    if coords.first() != coords.last() {
        coords.push(coords[0]);
    }
    let mut cum = Vec::with_capacity(coords.len());
    cum.push(0.0);
    let mut total = 0.0;
    for w in coords.windows(2) {
        total += (w[1].0 - w[0].0).hypot(w[1].1 - w[0].1);
        cum.push(total);
    }
    if total <= 1e-12 {
        return None;
    }
    let poly_only_ext = Poly2D::new(coords.clone(), Vec::new());
    Some(RingArcCache {
        coords,
        cum,
        total_len: total,
        poly_only_ext,
    })
}

#[inline]
fn ring_project(coords: &[(f64, f64)], cum: &[f64], total_len: f64, px: f64, py: f64) -> f64 {
    let mut best_d2 = f64::INFINITY;
    let mut best_s = 0.0;
    for i in 0..cum.len() - 1 {
        let a = coords[i];
        let b = coords[i + 1];
        let dx = b.0 - a.0;
        let dy = b.1 - a.1;
        let l2 = dx * dx + dy * dy;
        let (t, d2) = if l2 <= 0.0 {
            let ex = px - a.0;
            let ey = py - a.1;
            (0.0, ex * ex + ey * ey)
        } else {
            let t = (((px - a.0) * dx + (py - a.1) * dy) / l2).clamp(0.0, 1.0);
            let qx = a.0 + t * dx;
            let qy = a.1 + t * dy;
            let ex = px - qx;
            let ey = py - qy;
            (t, ex * ex + ey * ey)
        };
        if d2 < best_d2 {
            best_d2 = d2;
            best_s = cum[i] + t * l2.sqrt();
        }
    }
    if best_s >= total_len - 1e-12 {
        0.0
    } else {
        best_s
    }
}

#[inline]
fn ring_interpolate(coords: &[(f64, f64)], cum: &[f64], total_len: f64, dist: f64) -> (f64, f64) {
    let s = dist.rem_euclid(total_len);
    let pos = cum.partition_point(|&v| v <= s);
    let idx = pos.saturating_sub(1).min(cum.len() - 2);
    let seg_len = cum[idx + 1] - cum[idx];
    let frac = if seg_len > 1e-15 { (s - cum[idx]) / seg_len } else { 0.0 };
    let a = coords[idx];
    let b = coords[idx + 1];
    (a.0 + frac * (b.0 - a.0), a.1 + frac * (b.1 - a.1))
}

#[pyclass]
pub struct RustGeom {
    pub inner: Arc<Geom2D>,
    ring_cache: OnceLock<Option<RingArcCache>>,
}

impl RustGeom {
    pub fn peripheral_ring_centers_vec(
        &self,
        anchor: (f64, f64),
        width: f64,
        height: f64,
        rotation_deg: f64,
        max_distance: f64,
        clearance: f64,
    ) -> Vec<(f64, f64, f64)> {
        let Some(rc) = self.ring_cache.get_or_init(|| build_ring_arc_cache(&self.inner)).as_ref() else {
            return Vec::new();
        };
        let total = rc.total_len;
        let start = ring_project(&rc.coords, &rc.cum, total, anchor.0, anchor.1);
        let delta = (total / 10000.0).min(height / 10.0).max(1e-6);
        let probe = (clearance / 10.0).max(height * 0.001).max(1e-6);
        let rot = rotation_deg.to_radians();
        let (srot, crot) = rot.sin_cos();
        let mut out = Vec::with_capacity(36);
        for fraction in [0.0, -0.2, 0.2, -0.4, 0.4, -0.6, 0.6, -0.8] {
            let station = (start + fraction * max_distance).rem_euclid(total);
            let at = ring_interpolate(&rc.coords, &rc.cum, total, station);
            let a = ring_interpolate(&rc.coords, &rc.cum, total, station - delta);
            let b = ring_interpolate(&rc.coords, &rc.cum, total, station + delta);
            let mut nx = a.1 - b.1;
            let mut ny = b.0 - a.0;
            let norm = nx.hypot(ny);
            if norm == 0.0 {
                continue;
            }
            nx /= norm;
            ny /= norm;
            if rc.poly_only_ext.covers_pt(at.0 + nx * probe, at.1 + ny * probe) {
                nx = -nx;
                ny = -ny;
            }
            let local_x = nx * crot + ny * srot;
            let local_y = -nx * srot + ny * crot;
            let support = local_x.abs() * width * 0.5 + local_y.abs() * height * 0.5 + clearance;
            for mult in [1.0, 1.5, 2.0, 3.0] {
                let cx = at.0 + nx * support * mult;
                let cy = at.1 + ny * support * mult;
                let dist = (cx - anchor.0).hypot(cy - anchor.1);
                if dist <= max_distance {
                    out.push((dist, cx, cy));
                }
            }
        }
        out
    }
}

#[pymethods]
impl RustGeom {
    #[new]
    pub fn new(obj: &Bound<'_, PyAny>) -> PyResult<Self> {
        let g = py_to_geom2d(obj)?;
        Ok(Self {
            inner: Arc::new(g),
            ring_cache: OnceLock::new(),
        })
    }

    pub fn seg_clear(&self, ax: f64, ay: f64, bx: f64, by: f64, eps: f64) -> bool {
        let sb = Aabb::from_seg(ax, ay, bx, by);
        !self.inner.seg_inside_exceeds(ax, ay, bx, by, &sb, eps)
    }

    pub fn segs_clear_from_origin(&self, ox: f64, oy: f64, ends: Vec<(f64, f64)>, eps: f64) -> Vec<bool> {
        ends.into_iter()
            .map(|(ex, ey)| {
                let sb = Aabb::from_seg(ox, oy, ex, ey);
                !self.inner.seg_inside_exceeds(ox, oy, ex, ey, &sb, eps)
            })
            .collect()
    }

    pub fn segs_clear_batch(&self, starts: Vec<(f64, f64)>, ends: Vec<(f64, f64)>, eps: f64) -> Vec<bool> {
        starts
            .into_iter()
            .zip(ends)
            .map(|((ax, ay), (bx, by))| {
                let sb = Aabb::from_seg(ax, ay, bx, by);
                !self.inner.seg_inside_exceeds(ax, ay, bx, by, &sb, eps)
            })
            .collect()
    }

    pub fn peripheral_ring_centers(
        &self,
        anchor: (f64, f64),
        width: f64,
        height: f64,
        rotation_deg: f64,
        max_distance: f64,
        clearance: f64,
    ) -> Vec<(f64, f64, f64)> {
        self.peripheral_ring_centers_vec(anchor, width, height, rotation_deg, max_distance, clearance)
    }
}

struct SceneGrid {
    x0: f64,
    y0: f64,
    inv_dx: f64,
    inv_dy: f64,
    nx: usize,
    ny: usize,
    cells: Vec<Vec<u32>>,
    oversized: Vec<u32>,
}

impl SceneGrid {
    fn build(aabbs: &[Aabb]) -> Option<Self> {
        if aabbs.len() <= 16 {
            return None;
        }
        let mut x0 = f64::INFINITY;
        let mut y0 = f64::INFINITY;
        let mut x1 = f64::NEG_INFINITY;
        let mut y1 = f64::NEG_INFINITY;
        for bb in aabbs {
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
        for (idx, bb) in aabbs.iter().enumerate() {
            if bb.x1 < bb.x0 || bb.y1 < bb.y0 {
                continue;
            }
            let ix0 = (((bb.x0 - gx0) * inv_dx * (nx as f64)).floor() as isize).clamp(0, (nx - 1) as isize) as usize;
            let ix1 = (((bb.x1 - gx0) * inv_dx * (nx as f64)).floor() as isize).clamp(0, (nx - 1) as isize) as usize;
            let iy0 = (((bb.y0 - gy0) * inv_dy * (ny as f64)).floor() as isize).clamp(0, (ny - 1) as isize) as usize;
            let iy1 = (((bb.y1 - gy0) * inv_dy * (ny as f64)).floor() as isize).clamp(0, (ny - 1) as isize) as usize;
            let u = idx as u32;
            if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 144 {
                oversized.push(u);
            } else {
                for iy in iy0..=iy1 {
                    let row = iy * nx;
                    for ix in ix0..=ix1 {
                        cells[row + ix].push(u);
                    }
                }
            }
        }
        Some(Self { x0: gx0, y0: gy0, inv_dx, inv_dy, nx, ny, cells, oversized })
    }
}

#[pyclass]
pub struct RustScene {
    pub geoms: Vec<Arc<Geom2D>>,
    pub aabbs: Vec<Aabb>,
    grid: Option<SceneGrid>,
}

#[pymethods]
impl RustScene {
    #[new]
    pub fn new(items: Vec<PyRef<'_, RustGeom>>) -> Self {
        let geoms: Vec<Arc<Geom2D>> = items.iter().map(|rg| Arc::clone(&rg.inner)).collect();
        let aabbs: Vec<Aabb> = geoms.iter().map(|g| g.aabb()).collect();
        let grid = SceneGrid::build(&aabbs);
        Self { geoms, aabbs, grid }
    }

    pub fn len(&self) -> usize {
        self.geoms.len()
    }

    pub fn extend(&self, items: Vec<PyRef<'_, RustGeom>>) -> Self {
        let mut geoms = Vec::with_capacity(self.geoms.len() + items.len());
        let mut aabbs = Vec::with_capacity(self.aabbs.len() + items.len());
        for g in &self.geoms {
            geoms.push(Arc::clone(g));
        }
        aabbs.extend_from_slice(&self.aabbs);
        for rg in &items {
            aabbs.push(rg.inner.aabb());
            geoms.push(Arc::clone(&rg.inner));
        }
        let grid = SceneGrid::build(&aabbs);
        Self { geoms, aabbs, grid }
    }

    pub fn box_intersects_any(&self, x0: f64, y0: f64, x1: f64, y1: f64) -> bool {
        let r = Aabb { x0, y0, x1, y1 };
        self.intersects_aabb(&r)
    }
}

impl RustScene {
    #[inline]
    pub fn intersects_aabb(&self, r: &Aabb) -> bool {
        if let Some(ref g) = self.grid {
            for &u in &g.oversized {
                let i = u as usize;
                if self.aabbs[i].intersects(r) && self.geoms[i].intersects_aabb(r) {
                    return true;
                }
            }
            let ix0 = (((r.x0 - g.x0) * g.inv_dx * (g.nx as f64)).floor() as isize).clamp(0, (g.nx - 1) as isize) as usize;
            let ix1 = (((r.x1 - g.x0) * g.inv_dx * (g.nx as f64)).floor() as isize).clamp(0, (g.nx - 1) as isize) as usize;
            let iy0 = (((r.y0 - g.y0) * g.inv_dy * (g.ny as f64)).floor() as isize).clamp(0, (g.ny - 1) as isize) as usize;
            let iy1 = (((r.y1 - g.y0) * g.inv_dy * (g.ny as f64)).floor() as isize).clamp(0, (g.ny - 1) as isize) as usize;
            if ix0 == ix1 && iy0 == iy1 {
                for &u in &g.cells[iy0 * g.nx + ix0] {
                    let i = u as usize;
                    if self.aabbs[i].intersects(r) && self.geoms[i].intersects_aabb(r) {
                        return true;
                    }
                }
            } else {
                let mut seen: Vec<u32> = Vec::with_capacity(16);
                for iy in iy0..=iy1 {
                    let row = iy * g.nx;
                    for ix in ix0..=ix1 {
                        for &u in &g.cells[row + ix] {
                            if !seen.contains(&u) {
                                seen.push(u);
                                let i = u as usize;
                                if self.aabbs[i].intersects(r) && self.geoms[i].intersects_aabb(r) {
                                    return true;
                                }
                            }
                        }
                    }
                }
            }
            return false;
        }
        for (i, bb) in self.aabbs.iter().enumerate() {
            if bb.intersects(r) && self.geoms[i].intersects_aabb(r) {
                return true;
            }
        }
        false
    }
}

fn geom_dist_to_aabb(g: &Geom2D, r: &Aabb) -> f64 {
    match g {
        Geom2D::Point(px, py) => r.dist_to_pt(*px, *py),
        Geom2D::Line(coords, segs, _bb) => {
            let mut best2 = f64::INFINITY;
            for (i, w) in coords.windows(2).enumerate() {
                if segs[i].dist_sq_to_aabb(r) >= best2 {
                    continue;
                }
                let d2 = seg_aabb_dist_sq(w[0].0, w[0].1, w[1].0, w[1].1, r);
                if d2 < best2 {
                    best2 = d2;
                    if best2 == 0.0 {
                        return 0.0;
                    }
                }
            }
            best2.sqrt()
        }
        _ => 0.0,
    }
}

/// Fast candidate generation & predicate evaluation for unleadered unrotated requests.
/// Returns list of `(distance, cx, cy, needs_tie_fallback, needs_region_multi_check)`.
#[pyfunction]
#[pyo3(signature = (
    preferred_centers,
    preferred_only,
    anchor,
    width,
    height,
    max_distance,
    clearance,
    position_step,
    angles_deg,
    bounds,
    region,
    ring,
    scene,
    own_assoc,
    peer_assocs,
    no_leader_distance,
    assoc_margin,
    limit,
    include_peripheral_ring=false
))]
#[allow(clippy::too_many_arguments)]
pub fn filter_unled_candidates(
    preferred_centers: Vec<(f64, f64)>,
    preferred_only: bool,
    anchor: (f64, f64),
    width: f64,
    height: f64,
    max_distance: f64,
    clearance: f64,
    position_step: f64,
    angles_deg: Vec<f64>,
    bounds: &RustGeom,
    region: Option<&RustGeom>,
    ring: Option<&RustGeom>,
    scene: &RustScene,
    own_assoc: Option<&RustGeom>,
    peer_assocs: Option<Vec<PyRef<'_, RustGeom>>>,
    no_leader_distance: f64,
    assoc_margin: f64,
    limit: usize,
    include_peripheral_ring: bool,
) -> PyResult<Vec<(f64, f64, f64, bool, bool)>> {
    let bounds_g = &*bounds.inner;
    let region_g = region.map(|r| &*r.inner);
    let ring_g = ring.map(|r| &*r.inner);
    let own_g = own_assoc.map(|o| &*o.inner);
    let peer_gs: Vec<Arc<Geom2D>> = peer_assocs
        .map(|list| list.iter().map(|rg| Arc::clone(&rg.inner)).collect())
        .unwrap_or_default();

    let hw = width * 0.5;
    let hh = height * 0.5;
    let check_bounds = |r: &Aabb| -> Option<bool> {
        match bounds_g {
            Geom2D::Polygon(p) => Some(p.covers_aabb(r)),
            Geom2D::MultiPolygon(polys, bb) => {
                if !bb.covers(r) {
                    Some(false)
                } else if polys.iter().any(|p| p.covers_aabb(r)) {
                    Some(true)
                } else {
                    None
                }
            }
            _ => Some(false),
        }
    };

    let region_is_multi = matches!(region_g, Some(Geom2D::MultiPolygon(v, _)) if v.len() > 1);
    let bounds_is_multi = matches!(bounds_g, Geom2D::MultiPolygon(v, _) if v.len() > 1);

    let mut out: Vec<(f64, f64, f64, bool, bool)> = Vec::new();
    let mut verified_count: usize = 0;

    let mut test_center = |distance: f64, cx: f64, cy: f64| -> bool {
        let r = Aabb {
            x0: cx - hw,
            y0: cy - hh,
            x1: cx + hw,
            y1: cy + hh,
        };
        let mut need_multi_check = false;
        match check_bounds(&r) {
            Some(false) => return false,
            Some(true) => {}
            None => {
                if bounds_is_multi {
                    need_multi_check = true;
                } else {
                    return false;
                }
            }
        }
        if let Some(reg) = region_g {
            match reg {
                Geom2D::Polygon(p) => {
                    if !p.covers_aabb(&r) {
                        return false;
                    }
                }
                Geom2D::MultiPolygon(polys, bb) => {
                    if !bb.covers(&r) {
                        return false;
                    }
                    if !polys.iter().any(|p| p.covers_aabb(&r)) {
                        if region_is_multi {
                            need_multi_check = true;
                        } else {
                            return false;
                        }
                    }
                }
                _ => return false,
            }
        }
        if let Some(rg) = ring_g {
            if rg.intersects_aabb(&r) {
                return false;
            }
        }
        let mut need_tie_fallback = false;
        if no_leader_distance > 0.0 {
            if let Some(own) = own_g {
                let gap = geom_dist_to_aabb(own, &r);
                if gap > no_leader_distance {
                    return false;
                }
                let mut clear_peers = true;
                for other in &peer_gs {
                    let og = geom_dist_to_aabb(other, &r);
                    if !(gap + assoc_margin < og) {
                        clear_peers = false;
                        break;
                    }
                }
                if !clear_peers {
                    need_tie_fallback = true;
                }
            }
        }
        if scene.intersects_aabb(&r) {
            return false;
        }
        out.push((distance, cx, cy, need_tie_fallback, need_multi_check));
        if !need_tie_fallback && !need_multi_check {
            verified_count += 1;
        }
        limit > 0 && verified_count >= limit
    };

    // 1. preferred_centers
    for (cx, cy) in preferred_centers {
        let distance = (anchor.0 - cx).hypot(anchor.1 - cy);
        if distance <= max_distance {
            if test_center(distance, cx, cy) {
                return Ok(out);
            }
        }
    }
    if preferred_only {
        return Ok(out);
    }

    // 2. radial rings
    let mut step = (height.min(width) * 0.5 + clearance)
        .max(max_distance / 40.0)
        .max(1e-9);
    if position_step > 0.0 {
        step = step.min(position_step);
    }
    let mut radii = vec![0.0_f64];
    let mut radius = height.min(width) * 0.5 + clearance;
    while radius < max_distance {
        radii.push(radius);
        radius += step;
    }
    if max_distance != 0.0 {
        radii.push(max_distance);
    }

    let rad_angles: Vec<(f64, f64)> = angles_deg
        .iter()
        .map(|d| {
            let r = d.to_radians();
            (r.cos(), r.sin())
        })
        .collect();

    for distance in radii {
        if distance == 0.0 {
            if let Some(&(ca, sa)) = rad_angles.first() {
                if test_center(0.0, anchor.0 + 0.0 * ca, anchor.1 + 0.0 * sa) {
                    return Ok(out);
                }
            }
        } else {
            for &(ca, sa) in &rad_angles {
                if test_center(distance, anchor.0 + distance * ca, anchor.1 + distance * sa) {
                    return Ok(out);
                }
            }
        }
    }

    // 3. peripheral ring centers
    if include_peripheral_ring {
        if let Some(rg) = ring {
            for (dist, cx, cy) in rg.peripheral_ring_centers_vec(anchor, width, height, 0.0, max_distance, clearance) {
                if test_center(dist, cx, cy) {
                    return Ok(out);
                }
            }
        }
    }

    Ok(out)
}

#[derive(Clone)]
struct CandItem {
    req_idx: usize,
    cand_idx: usize,
    dist: f64,
    bx0: f64,
    by0: f64,
    bx1: f64,
    by1: f64,
    leader_pts: Option<Vec<(f64, f64)>>,
    leader_aabb: Aabb,
}

#[inline]
fn aabb_close(a: &Aabb, b: &Aabb, clear_sq: f64) -> bool {
    let dx = (a.x0 - b.x1).max(b.x0 - a.x1).max(0.0);
    let dy = (a.y0 - b.y1).max(b.y0 - a.y1).max(0.0);
    dx * dx + dy * dy <= clear_sq
}

fn polyline_dist_sq(p1: &[(f64, f64)], p2: &[(f64, f64)]) -> f64 {
    let mut best = f64::INFINITY;
    for w1 in p1.windows(2) {
        for w2 in p2.windows(2) {
            let d2 = seg_seg_dist_sq(w1[0].0, w1[0].1, w1[1].0, w1[1].1, w2[0].0, w2[0].1, w2[1].0, w2[1].1);
            if d2 < best {
                best = d2;
                if best == 0.0 {
                    return 0.0;
                }
            }
        }
    }
    best
}

fn polyline_aabb_dist_sq(pts: &[(f64, f64)], r: &Aabb) -> f64 {
    let mut best = f64::INFINITY;
    for w in pts.windows(2) {
        let d2 = seg_aabb_dist_sq(w[0].0, w[0].1, w[1].0, w[1].1, r);
        if d2 < best {
            best = d2;
            if best == 0.0 {
                return 0.0;
            }
        }
    }
    best
}

fn polyline_intersects_polyline_only_at_start(p1: &[(f64, f64)], p2: &[(f64, f64)]) -> bool {
    let mut any_hit = false;
    for w1 in p1.windows(2) {
        for w2 in p2.windows(2) {
            if seg_intersects_seg(w1[0].0, w1[0].1, w1[1].0, w1[1].1, w2[0].0, w2[0].1, w2[1].0, w2[1].1) {
                any_hit = true;
                break;
            }
        }
        if any_hit {
            break;
        }
    }
    if !any_hit {
        return false;
    }
    // Check shared start
    let s1 = p1[0];
    let s2 = p2[0];
    if (s1.0 - s2.0).hypot(s1.1 - s2.1) > 1e-8 {
        return true;
    }
    // Same start: check if they intersect anywhere else besides s1
    for (i1, w1) in p1.windows(2).enumerate() {
        for (i2, w2) in p2.windows(2).enumerate() {
            if let Some((ix, iy)) = crate::geom2d::seg_seg_point(w1[0].0, w1[0].1, w1[1].0, w1[1].1, w2[0].0, w2[0].1, w2[1].0, w2[1].1) {
                if (ix - s1.0).hypot(iy - s1.1) > 1e-7 {
                    return true;
                }
            } else if seg_intersects_seg(w1[0].0, w1[0].1, w1[1].0, w1[1].1, w2[0].0, w2[0].1, w2[1].0, w2[1].1) {
                // Collinear overlap on first segments?
                if i1 == 0 && i2 == 0 {
                    let len = crate::geom2d::seg_overlap_len(w1[0].0, w1[0].1, w1[1].0, w1[1].1, w2[0].0, w2[0].1, w2[1].0, w2[1].1);
                    if len > 1e-8 {
                        return true;
                    }
                } else {
                    return true;
                }
            }
        }
    }
    false
}

#[inline]
fn candidates_conflict(a: &CandItem, b: &CandItem, clear_sq: f64) -> bool {
    let ab = Aabb { x0: a.bx0, y0: a.by0, x1: a.bx1, y1: a.by1 };
    let bb = Aabb { x0: b.bx0, y0: b.by0, x1: b.bx1, y1: b.by1 };
    if aabb_close(&ab, &bb, clear_sq) {
        return true;
    }
    if let Some(ref lp_b) = b.leader_pts {
        if aabb_close(&ab, &b.leader_aabb, clear_sq) && polyline_aabb_dist_sq(lp_b, &ab) <= clear_sq {
            return true;
        }
    }
    if let Some(ref lp_a) = a.leader_pts {
        if aabb_close(&a.leader_aabb, &bb, clear_sq) && polyline_aabb_dist_sq(lp_a, &bb) <= clear_sq {
            return true;
        }
    }
    if let (Some(ref lp_a), Some(ref lp_b)) = (&a.leader_pts, &b.leader_pts) {
        if aabb_close(&a.leader_aabb, &b.leader_aabb, clear_sq) {
            if polyline_intersects_polyline_only_at_start(lp_a, lp_b) {
                return true;
            }
            if polyline_dist_sq(lp_a, lp_b) <= clear_sq {
                return true;
            }
        }
    }
    false
}

/// Exact greedy (3 turns) + bounded augment solver for unrotated candidates without departure zones.
/// requests_meta: Vec<(critical, required, priority)>
/// pools: Vec<Vec<(dist, bx0, by0, bx1, by1, Option<Vec<(f64, f64)>>)>>
/// seed_pairs: Vec<(req_idx, cand_idx)>
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn solve_layout_fast(
    requests_meta: Vec<(bool, bool, i64)>,
    pools: Vec<Vec<(f64, f64, f64, f64, f64, Option<Vec<(f64, f64)>>)>>,
    seed_pairs: Vec<(usize, usize)>,
    clearance: f64,
    search_rounds: usize,
    improve_budget: usize,
) -> Vec<(usize, usize)> {
    let n_reqs = requests_meta.len();
    if n_reqs == 0 {
        return Vec::new();
    }
    let clear_sq = clearance * clearance;

    let cand_pools: Vec<Vec<CandItem>> = pools
        .into_iter()
        .enumerate()
        .map(|(req_idx, pool)| {
            pool.into_iter()
                .enumerate()
                .map(|(cand_idx, (dist, bx0, by0, bx1, by1, leader_pts))| {
                    let leader_aabb = match &leader_pts {
                        Some(pts) if !pts.is_empty() => Aabb::from_pts(pts),
                        _ => Aabb { x0: 1.0, y0: 1.0, x1: 0.0, y1: 0.0 },
                    };
                    CandItem { req_idx, cand_idx, dist, bx0, by0, bx1, by1, leader_pts, leader_aabb }
                })
                .collect()
        })
        .collect();

    let mut prio_set: Vec<i64> = requests_meta.iter().map(|m| m.2).collect();
    prio_set.sort_unstable_by(|a, b| b.cmp(a));
    prio_set.dedup();

    let score_of = |placed: &[&CandItem]| -> (usize, usize, Vec<usize>, usize, f64) {
        let crit = placed.iter().filter(|c| requests_meta[c.req_idx].0).count();
        let req = placed.iter().filter(|c| requests_meta[c.req_idx].1).count();
        let pcounts: Vec<usize> = prio_set
            .iter()
            .map(|&p| placed.iter().filter(|c| requests_meta[c.req_idx].2 == p).count())
            .collect();
        let sum_d: f64 = placed.iter().map(|c| c.dist).sum();
        (crit, req, pcounts, placed.len(), -sum_d)
    };

    let better_score = |a: &(usize, usize, Vec<usize>, usize, f64), b: &(usize, usize, Vec<usize>, usize, f64)| -> bool {
        if a.0 != b.0 { return a.0 > b.0; }
        if a.1 != b.1 { return a.1 > b.1; }
        if a.2 != b.2 { return a.2 > b.2; }
        if a.3 != b.3 { return a.3 > b.3; }
        a.4 > b.4
    };

    // Build seed
    let mut seed: Vec<&CandItem> = Vec::new();
    for (ri, ci) in &seed_pairs {
        if *ri < cand_pools.len() && *ci < cand_pools[*ri].len() {
            let cand = &cand_pools[*ri][*ci];
            if !seed.iter().any(|o| candidates_conflict(cand, o, clear_sq)) {
                seed.push(cand);
            }
        }
    }
    let has_seed = !seed.is_empty();
    let seed_keys: HashSet<usize> = seed.iter().map(|c| c.req_idx).collect();

    let mut best: Vec<&CandItem> = seed.clone();
    let mut best_score = if seed.is_empty() { None } else { Some(score_of(&best)) };

    for turn in 0..search_rounds {
        let mut order: Vec<usize> = (0..n_reqs).collect();
        order.sort_by_key(|&idx| {
            let (crit, req, prio) = requests_meta[idx];
            let pool_len = if turn == 2 { cand_pools[idx].len() } else { 0 };
            let tie = if turn == 1 { -(idx as isize) } else { idx as isize };
            (!crit, !req, -prio, pool_len, tie)
        });
        let mut placed: Vec<&CandItem> = Vec::new();
        for ri in order {
            for cand in &cand_pools[ri] {
                if !placed.iter().any(|prev| candidates_conflict(cand, prev, clear_sq)) {
                    placed.push(cand);
                    break;
                }
            }
        }
        let sc = score_of(&placed);
        let placed_keys: HashSet<usize> = placed.iter().map(|c| c.req_idx).collect();
        if seed_keys.is_subset(&placed_keys) {
            if best_score.as_ref().map_or(true, |bs| better_score(&sc, bs)) {
                best_score = Some(sc);
                best = placed;
            }
        }
        if best.len() == n_reqs {
            break;
        }
    }

    if improve_budget > 0 && best.len() < n_reqs {
        let mut state: Vec<Option<&CandItem>> = vec![None; n_reqs];
        for c in &best {
            state[c.req_idx] = Some(*c);
        }
        let mut remaining = improve_budget;

        #[allow(clippy::too_many_arguments)]
        fn augment<'a>(
            key: usize,
            current: &Vec<Option<&'a CandItem>>,
            depth: usize,
            visiting: &mut HashSet<usize>,
            remaining: &mut usize,
            cand_pools: &'a [Vec<CandItem>],
            requests_meta: &[(bool, bool, i64)],
            clear_sq: f64,
            has_seed: bool,
        ) -> Option<Vec<Option<&'a CandItem>>> {
            if *remaining == 0 {
                return None;
            }
            *remaining -= 1;
            let mut choices: Vec<(usize, &'a CandItem, Vec<usize>)> = Vec::new();
            let my_prio = requests_meta[key].2;
            let max_c = if has_seed { 3 } else { 2 };
            for cand in &cand_pools[key] {
                let mut conflicts = Vec::new();
                for (other_idx, maybe_o) in current.iter().enumerate() {
                    if let Some(o) = maybe_o {
                        if candidates_conflict(cand, o, clear_sq) {
                            conflicts.push(other_idx);
                        }
                    }
                }
                if conflicts.is_empty() {
                    let mut res = current.clone();
                    res[key] = Some(cand);
                    return Some(res);
                }
                if depth > 0
                    && conflicts.len() <= max_c
                    && !conflicts
                        .iter()
                        .any(|&k| visiting.contains(&k) || requests_meta[k].2 > my_prio)
                {
                    choices.push((conflicts.len(), cand, conflicts));
                }
            }
            choices.sort_by_key(|item| item.0);
            visiting.insert(key);
            for (_, cand, conflicts) in choices.into_iter().take(16) {
                let mut trial = current.clone();
                for &ck in &conflicts {
                    trial[ck] = None;
                }
                trial[key] = Some(cand);
                let mut ok = true;
                for ck in conflicts {
                    if let Some(next_trial) = augment(
                        ck,
                        &trial,
                        depth - 1,
                        visiting,
                        remaining,
                        cand_pools,
                        requests_meta,
                        clear_sq,
                        has_seed,
                    ) {
                        trial = next_trial;
                    } else {
                        ok = false;
                        break;
                    }
                }
                if ok {
                    visiting.remove(&key);
                    return Some(trial);
                }
            }
            visiting.remove(&key);
            None
        }

        let mut missing: Vec<usize> = (0..n_reqs).filter(|&i| state[i].is_none()).collect();
        missing.sort_by_key(|&i| cand_pools[i].len());
        let init_depth = if has_seed { 5 } else { 3 };
        for key in missing {
            if remaining == 0 {
                break;
            }
            let mut visiting = HashSet::new();
            visiting.insert(key);
            if let Some(updated) = augment(
                key,
                &state,
                init_depth,
                &mut visiting,
                &mut remaining,
                &cand_pools,
                &requests_meta,
                clear_sq,
                has_seed,
            ) {
                state = updated;
            }
        }
        return state
            .into_iter()
            .filter_map(|opt| opt.map(|c| (c.req_idx, c.cand_idx)))
            .collect();
    }

    best.into_iter().map(|c| (c.req_idx, c.cand_idx)).collect()
}
