"""DXF rendering (PNG preview, inner-frame HD crop, and 100% vector A4/A3 PDF)
with TrueType glyph winding preservation and ODA CJK font normalization.

ezdxf 1.1.4's generic polygon nesting reorients some intersecting SimSun
contours (notably 图) incorrectly. Font outlines already carry nonzero winding;
use it for text only. CAD source entities and HATCH hole handling are untouched.
"""
from pathlib import Path


def normalize_dxf_cjk_fonts(doc):
    """Normalize broken/ODA-remapped CJK font references (e.g. SimSun.ttf -> simsun.ttc)."""
    changed = False
    for style in doc.styles:
        raw = str(getattr(style.dxf, "font", "") or "").strip()
        low = raw.lower()
        if low in ("simsun.ttf", "宋体", "songti", "hztxt.shx", "gbcbig.shx", "txt.shx", ""):
            if raw != "simsun.ttc":
                style.dxf.font = "simsun.ttc"
                changed = True
    return changed


def _make_font_winding_backend(MatplotlibBackend, PathPatch, to_matplotlib_path, text_handles):
    class FontWindingBackend(MatplotlibBackend):
        def draw_filled_paths(self, paths, properties):
            if properties.handle not in text_handles:
                return super().draw_filled_paths(paths, properties)
            self.ax.add_patch(
                PathPatch(
                    to_matplotlib_path(paths, detect_holes=False),
                    color=properties.color,
                    linewidth=0,
                    fill=True,
                    zorder=self._get_z(),
                )
            )
    return FontWindingBackend


def detect_inner_map_frame(doc):
    """Identify the inner map frame rectangle (typically 180×200 mm, aspect ~0.90) in modelspace.

    Returns (xmin, ymin, xmax, ymax) or None if not found.
    """
    msp = doc.modelspace()
    candidates = []
    for ent in msp.query("LWPOLYLINE"):
        try:
            pts = [(float(p[0]), float(p[1])) for p in ent.get_points("xy")]
        except Exception:
            continue
        if len(pts) < 4:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if w <= 1e-3 or h <= 1e-3:
            continue
        ratio = w / h
        # Match axis-aligned rectangle close to standard inner frame aspect (0.75..1.15)
        is_rect = len(pts) in (4, 5) and all(
            (abs(x - min(xs)) < w * 0.01 or abs(x - max(xs)) < w * 0.01)
            and (abs(y - min(ys)) < h * 0.01 or abs(y - max(ys)) < h * 0.01)
            for x, y in pts
        )
        if is_rect and 0.65 <= ratio <= 1.65:
            area = w * h
            is_inner_aspect = abs(ratio - 0.90) < 0.12
            candidates.append((is_inner_aspect, area, (min(xs), min(ys), max(xs), max(ys))))
    if not candidates:
        return None
    # Prefer rectangles matching ~0.90 inner frame aspect; if multiple (outer + inner), pick inner
    inner_matches = [c for c in candidates if c[0]]
    if inner_matches:
        inner_matches.sort(key=lambda c: c[1])
        return inner_matches[-1][2] if len(inner_matches) == 1 else inner_matches[0][2]
    candidates.sort(key=lambda c: c[1])
    return candidates[0][2]


def render_dxf(path, dpi=180, out_png_path=None, doc=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import PathPatch
    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from ezdxf.addons.drawing.properties import LayoutProperties
    from ezdxf.npshapes import to_matplotlib_path

    path = Path(path)
    out_png = Path(out_png_path) if out_png_path else path.with_suffix(".png")
    if doc is None:
        doc = ezdxf.readfile(str(path))
    normalize_dxf_cjk_fonts(doc)
    model = doc.modelspace()
    text_handles = {entity.dxf.handle for entity in model.query("TEXT MTEXT ATTRIB ATTDEF")}
    Backend = _make_font_winding_backend(MatplotlibBackend, PathPatch, to_matplotlib_path, text_handles)

    fig = plt.figure(dpi=dpi)
    try:
        ax = fig.add_axes((0, 0, 1, 1))
        properties = LayoutProperties.from_layout(model)
        properties.set_colors("#ffffff", "#222222")
        Frontend(RenderContext(doc), Backend(ax)).draw_layout(
            model, finalize=True, layout_properties=properties
        )
        fig.savefig(str(out_png), dpi=dpi, facecolor="#ffffff", transparent=False)
        from PIL import Image
        with Image.open(out_png) as preview:
            rgb = preview.convert("RGB")
        rgb.save(str(out_png))
    finally:
        plt.close(fig)
    return out_png


def render_dxf_inner_frame_hd(dxf_path, out_png_path=None, dpi=360, target_width_px=2400, doc=None):
    """Render only the inner map frame (removing title/header/legend outside frame) at high DPI."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import PathPatch
    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from ezdxf.addons.drawing.properties import LayoutProperties
    from ezdxf.npshapes import to_matplotlib_path

    dxf_path = Path(dxf_path)
    out_png = Path(out_png_path) if out_png_path else dxf_path.with_name(dxf_path.stem + "_框内.png")
    if doc is None:
        doc = ezdxf.readfile(str(dxf_path))
    normalize_dxf_cjk_fonts(doc)
    frame = detect_inner_map_frame(doc)
    if frame is None:
        return render_dxf(dxf_path, dpi=dpi, out_png_path=out_png, doc=doc)

    xmin, ymin, xmax, ymax = frame
    fw, fh = max(xmax - xmin, 1e-3), max(ymax - ymin, 1e-3)
    pad = min(fw, fh) * 0.004
    w_in = max(float(target_width_px) / float(dpi), 4.0)
    h_in = w_in * ((fh + 2 * pad) / (fw + 2 * pad))

    model = doc.modelspace()
    text_handles = {entity.dxf.handle for entity in model.query("TEXT MTEXT ATTRIB ATTDEF")}
    Backend = _make_font_winding_backend(MatplotlibBackend, PathPatch, to_matplotlib_path, text_handles)

    fig = plt.figure(figsize=(w_in, h_in), dpi=dpi)
    try:
        ax = fig.add_axes((0, 0, 1, 1))
        properties = LayoutProperties.from_layout(model)
        properties.set_colors("#ffffff", "#222222")
        Frontend(RenderContext(doc), Backend(ax)).draw_layout(
            model, finalize=True, layout_properties=properties
        )
        fig.set_size_inches(w_in, h_in, forward=True)
        ax.set_position((0, 0, 1, 1))
        ax.set_xlim(xmin - pad, xmax + pad)
        ax.set_ylim(ymin - pad, ymax + pad)
        ax.set_aspect("equal", adjustable="box")
        ax.axis("off")
        fig.savefig(str(out_png), dpi=dpi, facecolor="#ffffff", transparent=False)
        from PIL import Image
        with Image.open(out_png) as img:
            rgb = img.convert("RGB")
        rgb.save(str(out_png))
    finally:
        plt.close(fig)
    return out_png


def render_dxf_vector_pdf(dxf_path, out_pdf_path=None, paper="A4", doc=None):
    """Export DXF directly to a 100% vector A4 (210×297mm) or A3 (297×420mm) portrait PDF."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import PathPatch
    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from ezdxf.addons.drawing.properties import LayoutProperties
    from ezdxf.npshapes import to_matplotlib_path

    dxf_path = Path(dxf_path)
    out_pdf = Path(out_pdf_path) if out_pdf_path else dxf_path.with_suffix(".pdf")
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    if doc is None:
        doc = ezdxf.readfile(str(dxf_path))
    normalize_dxf_cjk_fonts(doc)
    model = doc.modelspace()
    text_handles = {entity.dxf.handle for entity in model.query("TEXT MTEXT ATTRIB ATTDEF")}
    Backend = _make_font_winding_backend(MatplotlibBackend, PathPatch, to_matplotlib_path, text_handles)

    paper_key = str(paper or "A4").strip().upper()
    if paper_key == "A3":
        w_mm, h_mm = 297.0, 420.0
    else:
        w_mm, h_mm = 210.0, 297.0
    w_in, h_in = w_mm / 25.4, h_mm / 25.4

    fig = plt.figure(figsize=(w_in, h_in))
    try:
        ax = fig.add_axes((0.02, 0.02, 0.96, 0.96))
        properties = LayoutProperties.from_layout(model)
        properties.set_colors("#ffffff", "#222222")
        Frontend(RenderContext(doc), Backend(ax)).draw_layout(
            model, finalize=True, layout_properties=properties
        )
        fig.set_size_inches(w_in, h_in, forward=True)
        ax.set_position((0.02, 0.02, 0.96, 0.96))
        ax.set_aspect("equal", adjustable="box")
        ax.axis("off")
        fig.savefig(str(out_pdf), format="pdf", facecolor="#ffffff", transparent=False)
    finally:
        plt.close(fig)
    return out_pdf
