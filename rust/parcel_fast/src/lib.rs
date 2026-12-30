use pyo3::prelude::*;

mod geom2d;
mod labeling_fast;
mod route_fast;

#[pymodule]
fn parcel_fast(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<labeling_fast::RustGeom>()?;
    m.add_class::<labeling_fast::RustScene>()?;
    m.add_function(wrap_pyfunction!(labeling_fast::filter_unled_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(labeling_fast::solve_layout_fast, m)?)?;
    m.add_class::<route_fast::RustRouteScene>()?;
    m.add_function(wrap_pyfunction!(route_fast::route_filter_options, m)?)?;
    Ok(())
}
