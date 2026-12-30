//! Exact 2D Euclidean primitives for parcel map labeling & routing acceleration.

pub const EPS: f64 = 1e-11;

#[derive(Clone, Copy, Debug)]
pub struct Aabb {
    pub x0: f64,
    pub y0: f64,
    pub x1: f64,
    pub y1: f64,
}

impl Aabb {
    #[inline]
    pub fn from_pts(pts: &[(f64, f64)]) -> Self {
        let mut x0 = f64::INFINITY;
        let mut y0 = f64::INFINITY;
        let mut x1 = f64::NEG_INFINITY;
        let mut y1 = f64::NEG_INFINITY;
        for &(x, y) in pts {
            if x < x0 { x0 = x; }
            if y < y0 { y0 = y; }
            if x > x1 { x1 = x; }
            if y > y1 { y1 = y; }
        }
        Self { x0, y0, x1, y1 }
    }

    #[inline]
    pub fn from_seg(ax: f64, ay: f64, bx: f64, by: f64) -> Self {
        Self {
            x0: ax.min(bx),
            y0: ay.min(by),
            x1: ax.max(bx),
            y1: ay.max(by),
        }
    }

    #[inline]
    pub fn intersects(&self, other: &Aabb) -> bool {
        self.x0 <= other.x1 && self.x1 >= other.x0 && self.y0 <= other.y1 && self.y1 >= other.y0
    }

    #[inline]
    pub fn covers(&self, other: &Aabb) -> bool {
        self.x0 <= other.x0 && self.y0 <= other.y0 && self.x1 >= other.x1 && self.y1 >= other.y1
    }

    #[inline]
    pub fn contains_pt(&self, px: f64, py: f64) -> bool {
        px >= self.x0 && px <= self.x1 && py >= self.y0 && py <= self.y1
    }

    #[inline]
    pub fn dist_sq_to_aabb(&self, other: &Aabb) -> f64 {
        let dx = (self.x0 - other.x1).max(other.x0 - self.x1).max(0.0);
        let dy = (self.y0 - other.y1).max(other.y0 - self.y1).max(0.0);
        dx * dx + dy * dy
    }

    #[inline]
    pub fn dist_to_pt(&self, px: f64, py: f64) -> f64 {
        let dx = (self.x0 - px).max(px - self.x1).max(0.0);
        let dy = (self.y0 - py).max(py - self.y1).max(0.0);
        (dx * dx + dy * dy).sqrt()
    }
}

#[inline]
pub fn cross(ax: f64, ay: f64, bx: f64, by: f64, cx: f64, cy: f64) -> f64 {
    (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
}

#[inline]
pub fn pt_on_seg(px: f64, py: f64, ax: f64, ay: f64, bx: f64, by: f64, tol: f64) -> bool {
    if px < ax.min(bx) - tol || px > ax.max(bx) + tol || py < ay.min(by) - tol || py > ay.max(by) + tol {
        return false;
    }
    let dx = bx - ax;
    let dy = by - ay;
    let len2 = dx * dx + dy * dy;
    if len2 <= tol * tol {
        return (px - ax) * (px - ax) + (py - ay) * (py - ay) <= tol * tol;
    }
    let c = ((px - ax) * dy - (py - ay) * dx).abs();
    c * c <= tol * tol * len2
}

#[inline]
pub fn pt_seg_dist_sq(px: f64, py: f64, ax: f64, ay: f64, bx: f64, by: f64) -> f64 {
    let dx = bx - ax;
    let dy = by - ay;
    let len2 = dx * dx + dy * dy;
    if len2 <= 0.0 {
        let ex = px - ax;
        let ey = py - ay;
        return ex * ex + ey * ey;
    }
    let t = (((px - ax) * dx + (py - ay) * dy) / len2).clamp(0.0, 1.0);
    let qx = ax + t * dx;
    let qy = ay + t * dy;
    let ex = px - qx;
    let ey = py - qy;
    ex * ex + ey * ey
}

#[inline]
pub fn seg_intersects_seg(ax: f64, ay: f64, bx: f64, by: f64, cx: f64, cy: f64, dx: f64, dy: f64) -> bool {
    if ax.max(bx) < cx.min(dx) - EPS
        || cx.max(dx) < ax.min(bx) - EPS
        || ay.max(by) < cy.min(dy) - EPS
        || cy.max(dy) < ay.min(by) - EPS
    {
        return false;
    }
    let d1 = cross(cx, cy, dx, dy, ax, ay);
    let d2 = cross(cx, cy, dx, dy, bx, by);
    let d3 = cross(ax, ay, bx, by, cx, cy);
    let d4 = cross(ax, ay, bx, by, dx, dy);
    if ((d1 > 0.0 && d2 < 0.0) || (d1 < 0.0 && d2 > 0.0))
        && ((d3 > 0.0 && d4 < 0.0) || (d3 < 0.0 && d4 > 0.0))
    {
        return true;
    }
    if d1.abs() <= EPS && pt_on_seg(ax, ay, cx, cy, dx, dy, 1e-11) {
        return true;
    }
    if d2.abs() <= EPS && pt_on_seg(bx, by, cx, cy, dx, dy, 1e-11) {
        return true;
    }
    if d3.abs() <= EPS && pt_on_seg(cx, cy, ax, ay, bx, by, 1e-11) {
        return true;
    }
    if d4.abs() <= EPS && pt_on_seg(dx, dy, ax, ay, bx, by, 1e-11) {
        return true;
    }
    false
}

/// Returns intersection point if two segments cross at a single isolated point (non-collinear).
#[inline]
pub fn seg_seg_point(ax: f64, ay: f64, bx: f64, by: f64, cx: f64, cy: f64, dx: f64, dy: f64) -> Option<(f64, f64)> {
    if !seg_intersects_seg(ax, ay, bx, by, cx, cy, dx, dy) {
        return None;
    }
    let r_x = bx - ax;
    let r_y = by - ay;
    let s_x = dx - cx;
    let s_y = dy - cy;
    let denom = r_x * s_y - r_y * s_x;
    if denom.abs() <= 1e-12 {
        return None;
    }
    let t = ((cx - ax) * s_y - (cy - ay) * s_x) / denom;
    Some((ax + t * r_x, ay + t * r_y))
}

#[inline]
pub fn seg_seg_dist_sq(ax: f64, ay: f64, bx: f64, by: f64, cx: f64, cy: f64, dx: f64, dy: f64) -> f64 {
    if seg_intersects_seg(ax, ay, bx, by, cx, cy, dx, dy) {
        return 0.0;
    }
    let d1 = pt_seg_dist_sq(ax, ay, cx, cy, dx, dy);
    let d2 = pt_seg_dist_sq(bx, by, cx, cy, dx, dy);
    let d3 = pt_seg_dist_sq(cx, cy, ax, ay, bx, by);
    let d4 = pt_seg_dist_sq(dx, dy, ax, ay, bx, by);
    d1.min(d2).min(d3).min(d4)
}

#[inline]
pub fn seg_intersects_aabb(ax: f64, ay: f64, bx: f64, by: f64, r: &Aabb) -> bool {
    if ax.max(bx) < r.x0 || ax.min(bx) > r.x1 || ay.max(by) < r.y0 || ay.min(by) > r.y1 {
        return false;
    }
    if r.contains_pt(ax, ay) || r.contains_pt(bx, by) {
        return true;
    }
    let mut t0 = 0.0_f64;
    let mut t1 = 1.0_f64;
    let dx = bx - ax;
    let dy = by - ay;
    for (p, q) in [(-dx, ax - r.x0), (dx, r.x1 - ax), (-dy, ay - r.y0), (dy, r.y1 - ay)] {
        if p == 0.0 {
            if q < 0.0 {
                return false;
            }
        } else {
            let t = q / p;
            if p < 0.0 {
                if t > t1 {
                    return false;
                }
                if t > t0 {
                    t0 = t;
                }
            } else {
                if t < t0 {
                    return false;
                }
                if t < t1 {
                    t1 = t;
                }
            }
        }
    }
    t0 <= t1
}

/// Checks if a segment enters the strict OPEN interior `(r.x0, r.x1) x (r.y0, r.y1)`.
#[inline]
pub fn seg_enters_open_aabb(ax: f64, ay: f64, bx: f64, by: f64, r: &Aabb) -> bool {
    let mut t0 = 0.0_f64;
    let mut t1 = 1.0_f64;
    let dx = bx - ax;
    let dy = by - ay;
    let checks = [
        (-dx, ax - r.x0),
        (dx, r.x1 - ax),
        (-dy, ay - r.y0),
        (dy, r.y1 - ay),
    ];
    for (p, q) in checks {
        if p.abs() <= 1e-15 {
            if q <= 0.0 {
                return false;
            }
        } else {
            let t = q / p;
            if p < 0.0 {
                if t > t1 { return false; }
                if t > t0 { t0 = t; }
            } else {
                if t < t0 { return false; }
                if t < t1 { t1 = t; }
            }
        }
    }
    t0 < t1 - 1e-12
}

#[inline]
pub fn seg_aabb_dist_sq(ax: f64, ay: f64, bx: f64, by: f64, r: &Aabb) -> f64 {
    if seg_intersects_aabb(ax, ay, bx, by, r) {
        return 0.0;
    }
    let corners = [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)];
    let mut best = f64::INFINITY;
    for &(cx, cy) in &corners {
        let d = pt_seg_dist_sq(cx, cy, ax, ay, bx, by);
        if d < best { best = d; }
    }
    let d_a = r.dist_to_pt(ax, ay);
    let d_b = r.dist_to_pt(bx, by);
    best.min(d_a * d_a).min(d_b * d_b)
}

/// Collinear or coincident length overlap between segment AB and segment CD.
#[inline]
pub fn seg_overlap_len(ax: f64, ay: f64, bx: f64, by: f64, cx: f64, cy: f64, dx: f64, dy: f64) -> f64 {
    let vx = bx - ax;
    let vy = by - ay;
    let len2 = vx * vx + vy * vy;
    if len2 <= 1e-18 {
        return 0.0;
    }
    let len = len2.sqrt();
    let ux = dx - cx;
    let uy = dy - cy;
    let len2_cd = ux * ux + uy * uy;
    if len2_cd <= 1e-18 {
        return 0.0;
    }
    let perp_c = ((cx - ax) * vy - (cy - ay) * vx).abs() / len;
    let perp_d = ((dx - ax) * vy - (dy - ay) * vx).abs() / len;
    if perp_c > 1e-7 || perp_d > 1e-7 {
        return 0.0;
    }
    let t_c = ((cx - ax) * vx + (cy - ay) * vy) / len;
    let t_d = ((dx - ax) * vx + (dy - ay) * vy) / len;
    let lo = t_c.min(t_d).max(0.0);
    let hi = t_c.max(t_d).min(len);
    (hi - lo).max(0.0)
}

#[derive(Clone, Debug)]
pub struct SegGrid {
    pub x0: f64,
    pub y0: f64,
    pub inv_dx: f64,
    pub inv_dy: f64,
    pub nx: usize,
    pub ny: usize,
    pub cells: Vec<Vec<u32>>,
    pub row_segs: Vec<Vec<u32>>,
}

impl SegGrid {
    pub fn build(aabb: &Aabb, seg_aabbs: &[Aabb]) -> Self {
        let n = ((seg_aabbs.len() as f64).sqrt().ceil() as usize).clamp(8, 64);
        let nx = n;
        let ny = n;
        let pad = 1e-9;
        let x0 = aabb.x0 - pad;
        let y0 = aabb.y0 - pad;
        let dx = ((aabb.x1 + pad) - x0).max(1e-9);
        let dy = ((aabb.y1 + pad) - y0).max(1e-9);
        let inv_dx = 1.0 / dx;
        let inv_dy = 1.0 / dy;
        let mut cells = vec![Vec::new(); nx * ny];
        let mut row_segs = vec![Vec::new(); ny];
        for (idx, sb) in seg_aabbs.iter().enumerate() {
            let ix0 = (((sb.x0 - pad - x0) * inv_dx * (nx as f64)).floor() as isize).clamp(0, (nx - 1) as isize) as usize;
            let ix1 = (((sb.x1 + pad - x0) * inv_dx * (nx as f64)).floor() as isize).clamp(0, (nx - 1) as isize) as usize;
            let iy0 = (((sb.y0 - pad - y0) * inv_dy * (ny as f64)).floor() as isize).clamp(0, (ny - 1) as isize) as usize;
            let iy1 = (((sb.y1 + pad - y0) * inv_dy * (ny as f64)).floor() as isize).clamp(0, (ny - 1) as isize) as usize;
            let u = idx as u32;
            for iy in iy0..=iy1 {
                row_segs[iy].push(u);
                let row_off = iy * nx;
                for ix in ix0..=ix1 {
                    cells[row_off + ix].push(u);
                }
            }
        }
        Self { x0, y0, inv_dx, inv_dy, nx, ny, cells, row_segs }
    }

    #[inline]
    pub fn row_for_y(&self, y: f64) -> usize {
        (((y - self.y0) * self.inv_dy * (self.ny as f64)).floor() as isize).clamp(0, (self.ny - 1) as isize) as usize
    }

    #[inline]
    pub fn cell_bounds(&self, q: &Aabb) -> (usize, usize, usize, usize) {
        let ix0 = (((q.x0 - self.x0) * self.inv_dx * (self.nx as f64)).floor() as isize).clamp(0, (self.nx - 1) as isize) as usize;
        let ix1 = (((q.x1 - self.x0) * self.inv_dx * (self.nx as f64)).floor() as isize).clamp(0, (self.nx - 1) as isize) as usize;
        let iy0 = (((q.y0 - self.y0) * self.inv_dy * (self.ny as f64)).floor() as isize).clamp(0, (self.ny - 1) as isize) as usize;
        let iy1 = (((q.y1 - self.y0) * self.inv_dy * (self.ny as f64)).floor() as isize).clamp(0, (self.ny - 1) as isize) as usize;
        (ix0, ix1, iy0, iy1)
    }
}

#[derive(Clone, Debug)]
pub struct Ring2D {
    pub coords: Vec<(f64, f64)>, // closed: first == last
    pub seg_aabbs: Vec<Aabb>,
    pub aabb: Aabb,
    pub grid: Option<SegGrid>,
}

impl Ring2D {
    pub fn new(mut coords: Vec<(f64, f64)>) -> Self {
        if coords.len() >= 2 && coords.first() != coords.last() {
            coords.push(coords[0]);
        }
        let aabb = Aabb::from_pts(&coords);
        let mut seg_aabbs = Vec::with_capacity(coords.len().saturating_sub(1));
        for w in coords.windows(2) {
            seg_aabbs.push(Aabb::from_seg(w[0].0, w[0].1, w[1].0, w[1].1));
        }
        let grid = if seg_aabbs.len() > 32 {
            Some(SegGrid::build(&aabb, &seg_aabbs))
        } else {
            None
        };
        Self { coords, seg_aabbs, aabb, grid }
    }

    #[inline]
    pub fn for_each_seg_in_aabb<F>(&self, q: &Aabb, mut f: F) -> bool
    where
        F: FnMut(usize) -> bool,
    {
        if let Some(ref g) = self.grid {
            let (ix0, ix1, iy0, iy1) = g.cell_bounds(q);
            if ix0 == ix1 && iy0 == iy1 {
                for &u in &g.cells[iy0 * g.nx + ix0] {
                    if f(u as usize) {
                        return true;
                    }
                }
            } else {
                let mut seen: Vec<u32> = Vec::with_capacity(16);
                for iy in iy0..=iy1 {
                    let row_off = iy * g.nx;
                    for ix in ix0..=ix1 {
                        for &u in &g.cells[row_off + ix] {
                            if !seen.contains(&u) {
                                seen.push(u);
                                if f(u as usize) {
                                    return true;
                                }
                            }
                        }
                    }
                }
            }
            false
        } else {
            for idx in 0..self.seg_aabbs.len() {
                if f(idx) {
                    return true;
                }
            }
            false
        }
    }

    /// Point-in-ring status: 0 = outside, 1 = strictly inside, 2 = on boundary.
    pub fn classify_pt(&self, px: f64, py: f64) -> u8 {
        if px < self.aabb.x0 || px > self.aabb.x1 || py < self.aabb.y0 || py > self.aabb.y1 {
            return 0;
        }
        let mut inside = false;
        if let Some(ref g) = self.grid {
            let iy = g.row_for_y(py);
            for &u in &g.row_segs[iy] {
                let idx = u as usize;
                let sa = &self.seg_aabbs[idx];
                let a = self.coords[idx];
                let b = self.coords[idx + 1];
                if px >= sa.x0 && px <= sa.x1 && py >= sa.y0 && py <= sa.y1 {
                    if pt_on_seg(px, py, a.0, a.1, b.0, b.1, 1e-12) {
                        return 2;
                    }
                }
                if (a.1 > py) != (b.1 > py) {
                    let x_int = a.0 + (py - a.1) * (b.0 - a.0) / (b.1 - a.1);
                    if px < x_int {
                        inside = !inside;
                    }
                }
            }
        } else {
            for (idx, w) in self.coords.windows(2).enumerate() {
                let sa = &self.seg_aabbs[idx];
                if px >= sa.x0 && px <= sa.x1 && py >= sa.y0 && py <= sa.y1 {
                    if pt_on_seg(px, py, w[0].0, w[0].1, w[1].0, w[1].1, 1e-12) {
                        return 2;
                    }
                }
                let (ax, ay) = w[0];
                let (bx, by) = w[1];
                if (ay > py) != (by > py) {
                    let x_int = ax + (py - ay) * (bx - ax) / (by - ay);
                    if px < x_int {
                        inside = !inside;
                    }
                }
            }
        }
        if inside { 1 } else { 0 }
    }

    #[inline]
    pub fn intersects_aabb_edges(&self, r: &Aabb) -> bool {
        if !self.aabb.intersects(r) {
            return false;
        }
        let q = Aabb { x0: r.x0 - 1e-11, y0: r.y0 - 1e-11, x1: r.x1 + 1e-11, y1: r.y1 + 1e-11 };
        self.for_each_seg_in_aabb(&q, |idx| {
            let a = self.coords[idx];
            let b = self.coords[idx + 1];
            self.seg_aabbs[idx].intersects(r) && seg_intersects_aabb(a.0, a.1, b.0, b.1, r)
        })
    }

    #[inline]
    pub fn enters_open_aabb(&self, r: &Aabb) -> bool {
        if !self.aabb.intersects(r) {
            return false;
        }
        let q = Aabb { x0: r.x0 - 1e-11, y0: r.y0 - 1e-11, x1: r.x1 + 1e-11, y1: r.y1 + 1e-11 };
        self.for_each_seg_in_aabb(&q, |idx| {
            let a = self.coords[idx];
            let b = self.coords[idx + 1];
            self.seg_aabbs[idx].intersects(r) && seg_enters_open_aabb(a.0, a.1, b.0, b.1, r)
        })
    }

    #[inline]
    pub fn intersects_seg(&self, ax: f64, ay: f64, bx: f64, by: f64, seg_box: &Aabb) -> bool {
        if !self.aabb.intersects(seg_box) {
            return false;
        }
        let q = Aabb { x0: seg_box.x0 - 1e-11, y0: seg_box.y0 - 1e-11, x1: seg_box.x1 + 1e-11, y1: seg_box.y1 + 1e-11 };
        self.for_each_seg_in_aabb(&q, |idx| {
            let a = self.coords[idx];
            let b = self.coords[idx + 1];
            self.seg_aabbs[idx].intersects(seg_box)
                && seg_intersects_seg(ax, ay, bx, by, a.0, a.1, b.0, b.1)
        })
    }
}

#[derive(Clone, Debug)]
pub struct Poly2D {
    pub exterior: Ring2D,
    pub holes: Vec<Ring2D>,
    pub aabb: Aabb,
}

impl Poly2D {
    pub fn new(ext: Vec<(f64, f64)>, holes_coords: Vec<Vec<(f64, f64)>>) -> Self {
        let exterior = Ring2D::new(ext);
        let aabb = exterior.aabb;
        let holes = holes_coords.into_iter().map(Ring2D::new).collect();
        Self { exterior, holes, aabb }
    }

    /// Shapely Polygon.covers(Point) equivalent (boundary inclusive).
    #[inline]
    pub fn covers_pt(&self, px: f64, py: f64) -> bool {
        if self.exterior.classify_pt(px, py) == 0 {
            return false;
        }
        for hole in &self.holes {
            // strictly inside hole -> not covered; on hole boundary (2) -> covered!
            if hole.classify_pt(px, py) == 1 {
                return false;
            }
        }
        true
    }

    /// Shapely Polygon.intersects(box) equivalent (exact for exterior + holes).
    pub fn intersects_aabb(&self, r: &Aabb) -> bool {
        if !self.aabb.intersects(r) {
            return false;
        }
        if self.exterior.intersects_aabb_edges(r) {
            return true;
        }
        for hole in &self.holes {
            if hole.intersects_aabb_edges(r) {
                return true;
            }
        }
        // Check center and all 4 corners (handles box completely inside poly or straddling non-intersecting hole)
        let cx = 0.5 * (r.x0 + r.x1);
        let cy = 0.5 * (r.y0 + r.y1);
        if self.covers_pt(cx, cy)
            || self.covers_pt(r.x0, r.y0)
            || self.covers_pt(r.x1, r.y0)
            || self.covers_pt(r.x1, r.y1)
            || self.covers_pt(r.x0, r.y1)
        {
            return true;
        }
        // Or polygon exterior vertex strictly inside box
        if let Some(&(vx, vy)) = self.exterior.coords.first() {
            if r.contains_pt(vx, vy) {
                return true;
            }
        }
        false
    }

    /// Shapely Polygon.covers(box) equivalent for axis-aligned box.
    pub fn covers_aabb(&self, r: &Aabb) -> bool {
        if !self.aabb.covers(r) {
            return false;
        }
        // All 4 corners must be covered
        if !self.covers_pt(r.x0, r.y0)
            || !self.covers_pt(r.x1, r.y0)
            || !self.covers_pt(r.x1, r.y1)
            || !self.covers_pt(r.x0, r.y1)
        {
            return false;
        }
        if self.exterior.enters_open_aabb(r) {
            return false;
        }
        for hole in &self.holes {
            if hole.enters_open_aabb(r) {
                return false;
            }
            // Also check if box center lies strictly inside a hole (e.g., hole strictly inside box edges touching? No, hole inside box means center or hole vertex in box!)
            if hole.aabb.intersects(r) {
                if let Some(&(hx, hy)) = hole.coords.first() {
                    if hx > r.x0 + 1e-11 && hx < r.x1 - 1e-11 && hy > r.y0 + 1e-11 && hy < r.y1 - 1e-11 {
                        return false;
                    }
                }
                let cx = 0.5 * (r.x0 + r.x1);
                let cy = 0.5 * (r.y0 + r.y1);
                if hole.classify_pt(cx, cy) == 1 {
                    return false;
                }
            }
        }
        true
    }

    /// Segment intersects polygon (touches or enters).
    pub fn intersects_seg(&self, ax: f64, ay: f64, bx: f64, by: f64, seg_box: &Aabb) -> bool {
        if !self.aabb.intersects(seg_box) {
            return false;
        }
        if self.covers_pt(ax, ay) || self.covers_pt(bx, by) {
            return true;
        }
        if self.exterior.intersects_seg(ax, ay, bx, by, seg_box) {
            return true;
        }
        for hole in &self.holes {
            if hole.intersects_seg(ax, ay, bx, by, seg_box) {
                return true;
            }
        }
        false
    }

    /// Compute exact clipped segment length inside polygon via parametric boundary intersections + midpoint sampling.
    pub fn seg_inside_len(&self, ax: f64, ay: f64, bx: f64, by: f64, seg_box: &Aabb) -> f64 {
        self.seg_inside_len_bounded(ax, ay, bx, by, seg_box, f64::INFINITY)
    }

    pub fn seg_inside_len_bounded(&self, ax: f64, ay: f64, bx: f64, by: f64, seg_box: &Aabb, limit: f64) -> f64 {
        if !self.aabb.intersects(seg_box) {
            return 0.0;
        }
        let dx = bx - ax;
        let dy = by - ay;
        let len = (dx * dx + dy * dy).sqrt();
        if len <= 1e-12 {
            return 0.0;
        }
        let mut ts = vec![0.0_f64, 1.0_f64];
        let q = Aabb { x0: seg_box.x0 - 1e-9, y0: seg_box.y0 - 1e-9, x1: seg_box.x1 + 1e-9, y1: seg_box.y1 + 1e-9 };
        let collect_ring = |ring: &Ring2D, ts: &mut Vec<f64>| {
            if !ring.aabb.intersects(&q) {
                return;
            }
            ring.for_each_seg_in_aabb(&q, |idx| {
                if !ring.seg_aabbs[idx].intersects(&q) {
                    return false;
                }
                let (cx, cy) = ring.coords[idx];
                let (ex, ey) = ring.coords[idx + 1];
                let rx = dx;
                let ry = dy;
                let sx = ex - cx;
                let sy = ey - cy;
                let denom = rx * sy - ry * sx;
                if denom.abs() > 1e-12 {
                    let t = ((cx - ax) * sy - (cy - ay) * sx) / denom;
                    let u = ((cx - ax) * ry - (cy - ay) * rx) / denom;
                    if t >= -1e-9 && t <= 1.0 + 1e-9 && u >= -1e-9 && u <= 1.0 + 1e-9 {
                        ts.push(t.clamp(0.0, 1.0));
                    }
                } else {
                    for (px, py) in [(cx, cy), (ex, ey)] {
                        let t = ((px - ax) * rx + (py - ay) * ry) / (len * len);
                        if t >= 0.0 && t <= 1.0 {
                            ts.push(t);
                        }
                    }
                }
                false
            });
        };
        collect_ring(&self.exterior, &mut ts);
        for h in &self.holes {
            collect_ring(h, &mut ts);
        }
        ts.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let mut inside_len = 0.0;
        for w in ts.windows(2) {
            let dt = w[1] - w[0];
            if dt <= 1e-12 {
                continue;
            }
            let tm = 0.5 * (w[0] + w[1]);
            let mx = ax + tm * dx;
            let my = ay + tm * dy;
            if self.covers_pt(mx, my) {
                inside_len += dt * len;
                if inside_len > limit {
                    return inside_len;
                }
            }
        }
        inside_len
    }
}

#[derive(Clone, Debug)]
pub enum Geom2D {
    Polygon(Poly2D),
    MultiPolygon(Vec<Poly2D>, Aabb),
    Line(Vec<(f64, f64)>, Vec<Aabb>, Aabb),
    Point(f64, f64),
    Empty,
}

impl Geom2D {
    pub fn aabb(&self) -> Aabb {
        match self {
            Geom2D::Polygon(p) => p.aabb,
            Geom2D::MultiPolygon(_, b) => *b,
            Geom2D::Line(_, _, b) => *b,
            Geom2D::Point(x, y) => Aabb { x0: *x, y0: *y, x1: *x, y1: *y },
            Geom2D::Empty => Aabb { x0: 1.0, y0: 1.0, x1: 0.0, y1: 0.0 },
        }
    }

    pub fn covers_aabb(&self, r: &Aabb) -> bool {
        match self {
            Geom2D::Polygon(p) => p.covers_aabb(r),
            Geom2D::MultiPolygon(polys, b) => {
                if !b.covers(r) {
                    return false;
                }
                // If single component covers box -> fast path
                if polys.iter().any(|p| p.covers_aabb(r)) {
                    return true;
                }
                false
            }
            _ => false,
        }
    }

    pub fn intersects_aabb(&self, r: &Aabb) -> bool {
        match self {
            Geom2D::Polygon(p) => p.intersects_aabb(r),
            Geom2D::MultiPolygon(polys, b) => b.intersects(r) && polys.iter().any(|p| p.intersects_aabb(r)),
            Geom2D::Line(coords, segs, b) => {
                if !b.intersects(r) { return false; }
                for (i, w) in coords.windows(2).enumerate() {
                    if segs[i].intersects(r) && seg_intersects_aabb(w[0].0, w[0].1, w[1].0, w[1].1, r) {
                        return true;
                    }
                }
                false
            }
            Geom2D::Point(x, y) => r.contains_pt(*x, *y),
            Geom2D::Empty => false,
        }
    }

    pub fn intersects_seg(&self, ax: f64, ay: f64, bx: f64, by: f64, sb: &Aabb) -> bool {
        match self {
            Geom2D::Polygon(p) => p.intersects_seg(ax, ay, bx, by, sb),
            Geom2D::MultiPolygon(polys, b) => b.intersects(sb) && polys.iter().any(|p| p.intersects_seg(ax, ay, bx, by, sb)),
            Geom2D::Line(coords, segs, b) => {
                if !b.intersects(sb) { return false; }
                for (i, w) in coords.windows(2).enumerate() {
                    if segs[i].intersects(sb) && seg_intersects_seg(ax, ay, bx, by, w[0].0, w[0].1, w[1].0, w[1].1) {
                        return true;
                    }
                }
                false
            }
            Geom2D::Point(x, y) => pt_on_seg(*x, *y, ax, ay, bx, by, 1e-11),
            Geom2D::Empty => false,
        }
    }

    pub fn seg_inside_len(&self, ax: f64, ay: f64, bx: f64, by: f64, sb: &Aabb) -> f64 {
        match self {
            Geom2D::Polygon(p) => p.seg_inside_len(ax, ay, bx, by, sb),
            Geom2D::MultiPolygon(polys, b) => {
                if !b.intersects(sb) { return 0.0; }
                polys.iter().map(|p| p.seg_inside_len(ax, ay, bx, by, sb)).sum()
            }
            _ => 0.0,
        }
    }

    #[inline]
    pub fn seg_inside_exceeds(&self, ax: f64, ay: f64, bx: f64, by: f64, sb: &Aabb, eps: f64) -> bool {
        match self {
            Geom2D::Polygon(p) => p.seg_inside_len_bounded(ax, ay, bx, by, sb, eps) > eps,
            Geom2D::MultiPolygon(polys, b) => {
                if !b.intersects(sb) { return false; }
                let mut total = 0.0;
                for p in polys {
                    total += p.seg_inside_len_bounded(ax, ay, bx, by, sb, eps - total);
                    if total > eps {
                        return true;
                    }
                }
                false
            }
            _ => false,
        }
    }
}
