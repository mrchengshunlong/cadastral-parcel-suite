"""主窗口：左侧导航 + 右侧四个步骤页面（数据源 → 字段对应 → 出图选项 → 出图）。

ParcelApp 持有全部界面变量与流程：读取字段、输入检查、设置文件、后台出图与结果；
页面类只负责控件与显示，由 refresh() 统一驱动，因此任何变量变化都会立即反映到所有页面。
"""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from batch_engine import recommended_workers

from . import tokens as T
from .controller import BatchRunner
from .pages import PAGE_META, DataPage, FieldsPage, OptionsPage, SetupPage
from .presets import apply_preset_to_form
from .run_page import RunPage
from .state import (FIELD_KEYS, META_DEFAULT_PAIRS, PAGES, Issue, JobForm, RunStats,
                    clean_path, default_template)
from .theme import Theme
from .widgets import NavItem, Toast, install_behaviours, separator

TITLE = '宗地三件套工具 · 批量出图'
GALLERY_NAME = '查看全部.html'
SETTINGS_NAME = '宗地三件套设置.json'
AUTO_READ_MS = 450   # 输入路径停顿多久后自动读取字段
POLL_MS = 100        # 后台事件轮询间隔


def launch(path):
    """用系统默认程序打开文件或文件夹（测试中替换为假函数）。"""
    path = str(path)
    if sys.platform == 'win32':
        os.startfile(path)
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', path])
    else:
        subprocess.Popen(['xdg-open', path])


def initial_dir(*texts):
    """文件对话框的起始目录：取第一个存在的路径（或其上级文件夹）。"""
    for text in texts:
        path = clean_path(text)
        if not path:
            continue
        try:
            for folder in (Path(path), Path(path).parent):
                if folder.is_dir():
                    return {'initialdir': str(folder)}
        except (OSError, ValueError):
            continue
    return {}


def _resolved(path):
    try:
        return str(Path(path).resolve()) if path else ''
    except (OSError, RuntimeError, ValueError):
        return str(path)


class ParcelApp:
    """宗地图批量出图窗口。runner 可注入假引擎（测试用），默认在线程中调用 batch_engine.run_batch。"""

    def __init__(self, root, runner=None):
        self.root = root
        root.title(TITLE)
        self.theme = Theme(root)
        install_behaviours(root)
        root.configure(background=T.WINDOW)
        self.runner = runner if runner is not None else BatchRunner()
        self.max_workers = recommended_workers()
        self._variables()
        self.field_boxes = {}           # 字段键 → FieldSelect（自检会检查这些控件）
        self.source_info = None         # inspect_source 的结果
        self.source_error = ''
        self.suggested = {}
        self._read_key = self._error_key = None   # (路径, 编码)：上次读取成功 / 失败时的输入
        self._fields_for = ''           # 已按其建议填写字段的图层
        self.active = self.attempted = self.stopping = self.close_when_done = False
        self.last_output = self.run_output = None
        self.started_at = None
        self.stats = RunStats()
        self.issues = []
        self.visited = set()            # 已离开过的设置页：之后在侧栏标出未完成项
        self.current = None
        self._title = TITLE
        self._destroyed = False
        self._refresh_job = self._read_job = self._poll_job = None
        self._window()
        self._build()
        self._traces()
        self._bindings()
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.show_page('data')
        self.refresh()
        self._poll_job = root.after(POLL_MS, self.poll)

    # ── 初始化 ──────────────────────────────────────────────────
    def _variables(self):
        root, form = self.root, JobForm()

        def text(value):
            return tk.StringVar(root, value)
        self.source, self.encoding = text(form.source), text(form.encoding)
        self.template, self.output = text(form.template), text(form.output)
        self.field_vars = {key: text('') for key in FIELD_KEYS}
        self.oids = text(form.oids)
        self.workers, self.tolerance = text(form.workers), text(form.tolerance)
        self.base_scale, self.dpi = text(form.base_scale), text(form.dpi)
        self.previews, self.inline = tk.BooleanVar(root, form.previews), tk.BooleanVar(root, form.inline)
        self.jzd_preparer = text(form.jzd_preparer)
        self.jzd_reviewer = text(form.jzd_reviewer)
        self.jzd_date = text(form.jzd_date)
        self.jzd_coord_decimals = text(form.jzd_coord_decimals)
        self.jzd_edge_decimals = text(form.jzd_edge_decimals)
        self.djdcb_marker = text(form.djdcb_marker)
        self.djdcb_line = text(form.djdcb_line)
        self.djdcb_unit = text(form.djdcb_unit)
        self.djdcb_date = text(form.djdcb_date)
        self.dxf_drawer = text(form.dxf_drawer)
        self.dxf_reviewer = text(form.dxf_reviewer)
        self.dxf_draw_date = text(form.dxf_draw_date)
        self.dxf_review_date = text(form.dxf_review_date)
        self.dxf_survey_note = text(form.dxf_survey_note)
        self.neighbor_source = text(form.neighbor_source)
        self.neighbor_encoding = text(form.neighbor_encoding)
        self.neighbor_owner_field = text(form.neighbor_owner_field)
        self.ledger_path = text(form.ledger_path)
        self.default_owner = text(form.default_owner)
        self.owner_override_mode = text(form.owner_override_mode)
        self.require_dwg = tk.BooleanVar(root, form.require_dwg)
        self.accoreconsole_path = text(form.accoreconsole_path)
        self.simple_export = tk.BooleanVar(root, form.simple_export)
        # ── 模块化预设与策略变量 ──
        self.preset = text(form.preset)
        self.topology_clean_mode = text(form.topology_clean_mode)
        self.topology_gap_tol_m = text(form.topology_gap_tol_m)
        self.topology_hole_max_m2 = text(form.topology_hole_max_m2)
        self.fallback_neighbor_source = text(form.fallback_neighbor_source)
        self.neighbor_crs_shift_x = text(form.neighbor_crs_shift_x)
        self.thinning_mode = text(form.thinning_mode)
        self.adaptive_max_pts = text(form.adaptive_max_pts)
        self.adaptive_max_area_err_pct = text(form.adaptive_max_area_err_pct)
        self.j1_anchor_source = text(form.j1_anchor_source)
        self.j_font_mode = text(form.j_font_mode)
        self.point_label_density_mode = text(form.point_label_density_mode)
        self.dense_j_min_dist_mm = text(form.dense_j_min_dist_mm)
        self.owner_label_style = text(form.owner_label_style)
        self.owner_dedup_mode = text(form.owner_dedup_mode)
        self.four_sides_mode = text(form.four_sides_mode)
        self.uncovered_owner_label = text(form.uncovered_owner_label)
        self.parcel_boundary_lineweight = text(form.parcel_boundary_lineweight)
        self.area_mode = text(form.area_mode)
        self.jzd_show_building_footprint = tk.BooleanVar(root, form.jzd_show_building_footprint)
        self.djdcb_engine = text(form.djdcb_engine)
        self.djdcb_line_pos = text(form.djdcb_line_pos)
        self.djdcb_anchor_j1 = tk.BooleanVar(root, form.djdcb_anchor_j1)
        self.djdcb_todo_mode = text(form.djdcb_todo_mode)
        self.djdcb_include_sketch_map = tk.BooleanVar(root, form.djdcb_include_sketch_map)
        self.djdcb_sketch_map_mode = text(form.djdcb_sketch_map_mode)
        self.djdcb_include_jzd_appendix = tk.BooleanVar(root, form.djdcb_include_jzd_appendix)
        self.meta_vars = {attr: text(getattr(form, attr)) for attr, _ in META_DEFAULT_PAIRS}
        self.export_vector_pdf = text(form.export_vector_pdf)
        self.export_inner_png = tk.BooleanVar(root, form.export_inner_png)
        self.export_pdf_bundle = tk.BooleanVar(root, form.export_pdf_bundle)
        self.export_summary_xlsx = tk.BooleanVar(root, form.export_summary_xlsx)

    def _window(self):
        """默认 1180×780、最小 980×640（逻辑像素），按屏幕缩放并限制在屏幕内，居中显示。"""
        root, px = self.root, self.theme.px
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        width = min(px(T.WINDOW_SIZE[0]), int(screen_w * .94))
        height = min(px(T.WINDOW_SIZE[1]), int(screen_h * .88))
        self.default_size = (width, height)
        self.min_size = (min(px(T.MIN_SIZE[0]), width), min(px(T.MIN_SIZE[1]), height))
        root.minsize(*self.min_size)
        x, y = max(0, (screen_w - width) // 2), max(0, (screen_h - height) // 2 - px(16))
        root.geometry('%dx%d+%d+%d' % (width, height, x, y))
        painter = self.theme.painter
        icons = [self.theme.photo(('app-icon', size), lambda size=size: painter.app_icon(size)) for size in (64, 32, 16)]
        try:
            root.iconphoto(True, *icons)
        except tk.TclError:
            pass

    def _build(self):
        root, theme, px = self.root, self.theme, self.theme.px
        root.columnconfigure(2, weight=1)
        root.rowconfigure(0, weight=1)
        self._build_sidebar()
        separator(root, '#E5E7EB', 'vertical').grid(row=0, column=1, sticky='ns')

        content = ttk.Frame(root, style='window.TFrame', padding=(px(T.PAGE_PADDING), px(22), px(14), px(18)))
        content.grid(row=0, column=2, sticky='nsew')
        content.columnconfigure(0, weight=1)
        content.rowconfigure(1, weight=1)
        header = ttk.Frame(content, style='window.TFrame')
        header.grid(row=0, column=0, sticky='ew', padx=(0, px(14)), pady=(0, px(16)))
        header.columnconfigure(0, weight=1)
        self.page_title = ttk.Label(header, style=theme.label_style('large_title', 'primary', 'window'))
        self.page_title.grid(row=0, column=0, sticky='w')
        self.page_subtitle = ttk.Label(header, style=theme.label_style('body', 'secondary', 'window'))
        self.page_subtitle.grid(row=1, column=0, sticky='w', pady=(px(2), 0))
        self.toast = Toast(header, theme, 'window')
        self.toast.place_in(row=0, column=1, rowspan=2, sticky='e', padx=(px(12), 0))

        stack = ttk.Frame(content, style='window.TFrame')
        stack.grid(row=1, column=0, sticky='nsew')
        stack.columnconfigure(0, weight=1)
        stack.rowconfigure(0, weight=1)
        self.pages = {}
        for page_class in (DataPage, FieldsPage, OptionsPage, RunPage):
            page = page_class(stack, self)
            page.grid(row=0, column=0, sticky='nsew')
            page.grid_remove()
            self.pages[page.key] = page
        self.run_page = self.pages['run']
        # 旧版界面与自检使用的控件名
        self.start_button, self.stop_button = self.run_page.start_button, self.run_page.stop_button
        self.table = self.run_page.table

    def _build_sidebar(self):
        theme, px = self.theme, self.theme.px
        side = ttk.Frame(self.root, style='side.TFrame', width=px(T.SIDEBAR_WIDTH))
        side.grid(row=0, column=0, sticky='ns')
        side.grid_propagate(False)
        side.columnconfigure(0, weight=1)
        self.sidebar = side

        brand = ttk.Frame(side, style='side.TFrame', padding=(px(20), px(22), px(12), px(12)))
        brand.grid(row=0, column=0, sticky='ew')
        size = px(34)
        logo = theme.photo(('brand-logo', size), lambda: theme.painter.app_icon(size))
        ttk.Label(brand, image=logo, style='side.TLabel').grid(row=0, column=0, rowspan=2, padx=(0, px(10)))
        ttk.Label(brand, text='宗地三件套工具', style=theme.label_style('brand', 'primary', 'side')).grid(
            row=0, column=1, sticky='sw')
        ttk.Label(brand, text='2004 DWG · 界址点 · 调查表', style=theme.label_style('caption', 'secondary', 'side')).grid(
            row=1, column=1, sticky='nw')

        row = 1

        def section(text):
            nonlocal row
            ttk.Label(side, text=text, style=theme.label_style('section', 'tertiary', 'side')).grid(
                row=row, column=0, sticky='w', padx=px(22), pady=(px(12), px(4)))
            row += 1

        def item(text, icon, command):
            nonlocal row
            widget = NavItem(side, theme, text, icon, command)
            widget.configure(width=1)
            widget.grid(row=row, column=0, sticky='ew', pady=(0, px(1)))
            row += 1
            return widget

        section('工作流程')
        self.nav = {}
        for key in PAGES:
            title, _subtitle, icon = PAGE_META[key]
            self.nav[key] = item(title, icon, lambda key=key: self.show_page(key))
        side.rowconfigure(row, weight=1)
        row += 1
        section('成果')
        self.nav_gallery = item('成果图库', 'gallery', self.open_gallery)
        self.nav_folder = item('成果文件夹', 'folder', self.open_output)
        section('设置文件')
        self.nav_load = item('加载设置…', 'import', self.load_settings)
        self.nav_save = item('保存设置…', 'export', self.save_settings)
        self.hint = ttk.Label(side, text='Ctrl+1–4 切换步骤\nCtrl+Enter 开始出图',
                              style=theme.label_style('caption', 'tertiary', 'side'), justify='left')
        self.hint.grid(row=row, column=0, sticky='w', padx=px(22), pady=(px(14), px(18)))

    def _traces(self):
        for variable in (self.source, self.encoding):
            variable.trace_add('write', self._source_changed)
        for variable in (self.template, self.output, self.oids, self.workers, self.tolerance, self.base_scale,
                         self.dpi, self.previews, self.inline, self.jzd_preparer, self.jzd_reviewer, self.jzd_date,
                         self.jzd_coord_decimals, self.jzd_edge_decimals, self.djdcb_marker, self.djdcb_line,
                         self.djdcb_unit, self.djdcb_date, self.dxf_drawer, self.dxf_reviewer, self.dxf_draw_date,
                         self.dxf_review_date, self.dxf_survey_note, self.neighbor_source, self.neighbor_encoding,
                         self.neighbor_owner_field, self.ledger_path, self.default_owner, self.owner_override_mode,
                         self.require_dwg, self.accoreconsole_path, self.simple_export,
                         self.preset, self.topology_clean_mode, self.topology_gap_tol_m, self.topology_hole_max_m2,
                         self.fallback_neighbor_source, self.neighbor_crs_shift_x, self.thinning_mode,
                         self.adaptive_max_pts, self.adaptive_max_area_err_pct, self.j1_anchor_source,
                         self.j_font_mode, self.point_label_density_mode, self.dense_j_min_dist_mm, self.owner_label_style,
                         self.owner_dedup_mode, self.four_sides_mode, self.uncovered_owner_label,
                         self.parcel_boundary_lineweight, self.area_mode, self.jzd_show_building_footprint,
                         self.djdcb_engine, self.djdcb_line_pos, self.djdcb_anchor_j1, self.djdcb_todo_mode,
                         self.djdcb_include_sketch_map, self.djdcb_sketch_map_mode, self.djdcb_include_jzd_appendix,
                         self.export_vector_pdf, self.export_inner_png, self.export_pdf_bundle,
                         self.export_summary_xlsx, *self.meta_vars.values(), *self.field_vars.values()):
            variable.trace_add('write', self.schedule_refresh)

    def _bindings(self):
        root = self.root

        def shortcut(action, *args):
            def handler(_event):
                action(*args)
                return 'break'
            return handler
        for index, key in enumerate(PAGES, 1):
            root.bind('<Control-Key-%d>' % index, shortcut(self.show_page, key))
        for keys, action in ((('o', 'O'), self.pick_source), (('s', 'S'), self.save_settings),
                             (('l', 'L'), self.load_settings)):
            for key in keys:
                root.bind('<Control-%s>' % key, shortcut(action))
        for sequence in ('<Control-Return>', '<Control-KP_Enter>'):
            root.bind(sequence, shortcut(self.start))

    # ── 页面 ────────────────────────────────────────────────────
    def show_page(self, key):
        page = self.pages.get(key)
        if page is None:
            return
        previous = self.current
        if previous != key:
            if previous in ('data', 'fields', 'options'):
                self.visited.add(previous)
            focus = self._focus_widget()
            for name, other in self.pages.items():
                if name != key:
                    other.grid_remove()
            page.grid()
            self.current = key
            if previous is not None and focus is not None and str(focus).startswith(str(self.pages[previous])):
                self.nav[key].focus_set()  # 焦点不能留在隐藏的页面里
        title, subtitle, _icon = PAGE_META[key]
        self.page_title.configure(text=title)
        self.page_subtitle.configure(text=subtitle)
        for name, item in self.nav.items():
            item.set_selected(name == key)
        self.schedule_refresh()

    def _focus_widget(self):
        try:
            return self.root.focus_get()
        except (KeyError, tk.TclError):
            return None

    def next_page(self):
        index = PAGES.index(self.current) if self.current in PAGES else 0
        if index < len(PAGES) - 1:
            self.show_page(PAGES[index + 1])

    def previous_page(self):
        index = PAGES.index(self.current) if self.current in PAGES else 0
        if index > 0:
            self.show_page(PAGES[index - 1])

    # ── 表单 ────────────────────────────────────────────────────
    def form(self):
        return JobForm(source=self.source.get(), encoding=self.encoding.get(), template=self.template.get(),
                       output=self.output.get(), fields={key: var.get() for key, var in self.field_vars.items()},
                       oids=self.oids.get(), workers=self.workers.get(), tolerance=self.tolerance.get(),
                       base_scale=self.base_scale.get(), dpi=self.dpi.get(), previews=bool(self.previews.get()),
                       inline=bool(self.inline.get()), jzd_preparer=self.jzd_preparer.get(),
                       jzd_reviewer=self.jzd_reviewer.get(), jzd_date=self.jzd_date.get(),
                       jzd_coord_decimals=self.jzd_coord_decimals.get(),
                       jzd_edge_decimals=self.jzd_edge_decimals.get(),
                       djdcb_marker=self.djdcb_marker.get(), djdcb_line=self.djdcb_line.get(),
                       djdcb_unit=self.djdcb_unit.get(), djdcb_date=self.djdcb_date.get(),
                       dxf_drawer=self.dxf_drawer.get(), dxf_reviewer=self.dxf_reviewer.get(),
                       dxf_draw_date=self.dxf_draw_date.get(), dxf_review_date=self.dxf_review_date.get(),
                       dxf_survey_note=self.dxf_survey_note.get(),
                       neighbor_source=self.neighbor_source.get(),
                       neighbor_encoding=self.neighbor_encoding.get(),
                       neighbor_owner_field=self.neighbor_owner_field.get(),
                       ledger_path=self.ledger_path.get(), default_owner=self.default_owner.get(),
                       owner_override_mode=self.owner_override_mode.get(),
                       require_dwg=bool(self.require_dwg.get()),
                       accoreconsole_path=self.accoreconsole_path.get(),
                       simple_export=bool(self.simple_export.get()),
                       preset=self.preset.get(),
                       topology_clean_mode=self.topology_clean_mode.get(),
                       topology_gap_tol_m=self.topology_gap_tol_m.get(),
                       topology_hole_max_m2=self.topology_hole_max_m2.get(),
                       fallback_neighbor_source=self.fallback_neighbor_source.get(),
                       neighbor_crs_shift_x=self.neighbor_crs_shift_x.get(),
                       thinning_mode=self.thinning_mode.get(),
                       adaptive_max_pts=self.adaptive_max_pts.get(),
                       adaptive_max_area_err_pct=self.adaptive_max_area_err_pct.get(),
                       j1_anchor_source=self.j1_anchor_source.get(),
                       j_font_mode=self.j_font_mode.get(),
                       point_label_density_mode=self.point_label_density_mode.get(),
                       dense_j_min_dist_mm=self.dense_j_min_dist_mm.get(),
                       owner_label_style=self.owner_label_style.get(),
                       owner_dedup_mode=self.owner_dedup_mode.get(),
                       four_sides_mode=self.four_sides_mode.get(),
                       uncovered_owner_label=self.uncovered_owner_label.get(),
                       parcel_boundary_lineweight=self.parcel_boundary_lineweight.get(),
                       area_mode=self.area_mode.get(),
                       jzd_show_building_footprint=bool(self.jzd_show_building_footprint.get()),
                       djdcb_engine=self.djdcb_engine.get(),
                       djdcb_line_pos=self.djdcb_line_pos.get(),
                       djdcb_anchor_j1=bool(self.djdcb_anchor_j1.get()),
                       djdcb_todo_mode=self.djdcb_todo_mode.get(),
                       djdcb_include_sketch_map=bool(self.djdcb_include_sketch_map.get()),
                       djdcb_sketch_map_mode=self.djdcb_sketch_map_mode.get(),
                       djdcb_include_jzd_appendix=bool(self.djdcb_include_jzd_appendix.get()),
                       export_vector_pdf=self.export_vector_pdf.get(),
                       export_inner_png=bool(self.export_inner_png.get()),
                       export_pdf_bundle=bool(self.export_pdf_bundle.get()),
                       export_summary_xlsx=bool(self.export_summary_xlsx.get()),
                       **{attr: var.get() for attr, var in self.meta_vars.items()})

    def apply_form(self, form):
        """把设置写回界面；字段在读取图层之后再写入，保证与保存时完全一致。"""
        workers = str(form.workers).strip()
        if workers.isdigit() and int(workers) > self.max_workers:  # 设置来自核心更多的电脑
            workers = str(self.max_workers)
        for variable, value in ((self.source, form.source), (self.encoding, form.encoding or 'auto'),
                                (self.template, form.template), (self.output, form.output), (self.oids, form.oids),
                                (self.workers, workers), (self.tolerance, form.tolerance),
                                (self.base_scale, form.base_scale), (self.dpi, form.dpi),
                                (self.jzd_preparer, form.jzd_preparer), (self.jzd_reviewer, form.jzd_reviewer),
                                (self.jzd_date, form.jzd_date),
                                (self.jzd_coord_decimals, form.jzd_coord_decimals or '2'),
                                (self.jzd_edge_decimals, form.jzd_edge_decimals or '2'),
                                (self.djdcb_marker, form.djdcb_marker or '无标志'),
                                (self.djdcb_line, form.djdcb_line or '两点连线'),
                                (self.djdcb_unit, form.djdcb_unit),
                                (self.djdcb_date, form.djdcb_date),
                                (self.dxf_drawer, form.dxf_drawer), (self.dxf_reviewer, form.dxf_reviewer),
                                (self.dxf_draw_date, form.dxf_draw_date), (self.dxf_review_date, form.dxf_review_date),
                                (self.dxf_survey_note, form.dxf_survey_note),
                                (self.neighbor_source, form.neighbor_source),
                                (self.neighbor_encoding, form.neighbor_encoding or 'auto'),
                                (self.neighbor_owner_field, form.neighbor_owner_field),
                                (self.ledger_path, form.ledger_path),
                                (self.default_owner, form.default_owner),
                                (self.owner_override_mode, form.owner_override_mode or 'fill_empty'),
                                (self.accoreconsole_path, form.accoreconsole_path),
                                (self.preset, form.preset or 'generic'),
                                (self.topology_clean_mode, form.topology_clean_mode or 'off'),
                                (self.topology_gap_tol_m, form.topology_gap_tol_m or '3'),
                                (self.topology_hole_max_m2, form.topology_hole_max_m2 or '50'),
                                (self.fallback_neighbor_source, form.fallback_neighbor_source),
                                (self.neighbor_crs_shift_x, form.neighbor_crs_shift_x or '0'),
                                (self.thinning_mode, form.thinning_mode or 'fixed'),
                                (self.adaptive_max_pts, form.adaptive_max_pts or '100'),
                                (self.adaptive_max_area_err_pct, form.adaptive_max_area_err_pct or '1.5'),
                                (self.j1_anchor_source, form.j1_anchor_source),
                                (self.j_font_mode, form.j_font_mode or 'auto'),
                                (self.point_label_density_mode, form.point_label_density_mode or 'all'),
                                (self.dense_j_min_dist_mm, form.dense_j_min_dist_mm or '4.6'),
                                (self.owner_label_style, form.owner_label_style or 'classic'),
                                (self.owner_dedup_mode, form.owner_dedup_mode or 'off'),
                                (self.four_sides_mode, form.four_sides_mode or 'robust'),
                                (self.uncovered_owner_label, form.uncovered_owner_label or '国有土地'),
                                (self.parcel_boundary_lineweight, form.parcel_boundary_lineweight or '30'),
                                (self.area_mode, form.area_mode or 'geometry'),
                                (self.djdcb_engine, form.djdcb_engine or 'template'),
                                (self.djdcb_line_pos, form.djdcb_line_pos or '中'),
                                (self.djdcb_todo_mode, form.djdcb_todo_mode or 'blank'),
                                (self.djdcb_sketch_map_mode, form.djdcb_sketch_map_mode or 'inner_frame'),
                                (self.export_vector_pdf, form.export_vector_pdf or 'off')):
            variable.set(value)
        for attr, var in self.meta_vars.items():
            var.set(str(getattr(form, attr, '') or ''))
        self.previews.set(bool(form.previews))
        self.inline.set(bool(form.inline))
        self.require_dwg.set(bool(form.require_dwg))
        self.simple_export.set(bool(form.simple_export))
        self.jzd_show_building_footprint.set(bool(form.jzd_show_building_footprint))
        self.djdcb_anchor_j1.set(bool(form.djdcb_anchor_j1))
        self.djdcb_include_sketch_map.set(bool(form.djdcb_include_sketch_map))
        self.djdcb_include_jzd_appendix.set(bool(form.djdcb_include_jzd_appendix))
        self.export_inner_png.set(bool(form.export_inner_png))
        self.export_pdf_bundle.set(bool(form.export_pdf_bundle))
        self.export_summary_xlsx.set(bool(form.export_summary_xlsx))
        source = clean_path(form.source)
        if source and Path(source).is_file():
            self.read_fields(silent=True)
        for key in FIELD_KEYS:
            self.field_vars[key].set(form.fields.get(key) or '')
        self._fields_for = _resolved(source)
        self.schedule_refresh()

    def collect_issues(self, form=None):
        form = form or self.form()
        issues = form.issues(self.source_fields(), self.max_workers)
        if self.source_error_current() and not any(issue.key == 'source' for issue in issues):
            issues.insert(0, Issue('data', 'source', '无法读取图层：%s' % self.source_error))
        return issues

    def schedule_refresh(self, *_args):
        if self._refresh_job is None and not self._destroyed:
            self._refresh_job = self.root.after_idle(self.refresh)

    def refresh(self):
        """按当前变量更新所有页面、侧栏徽标和结果按钮。"""
        self._refresh_job = None
        if self._destroyed:
            return
        form = self.form()
        issues = self.collect_issues(form)
        self.issues = issues
        grouped = {key: [] for key in PAGES}
        for issue in issues:
            grouped.setdefault(issue.page, []).append(issue)
        for key in ('data', 'fields', 'options'):
            self.pages[key].refresh(grouped[key])
            if not grouped[key]:
                badge = ('check',)
            elif self.attempted or key in self.visited:
                badge = ('dot', 'bad' if self.attempted else 'warn')
            else:
                badge = None
            self.nav[key].set_badge(badge)
        if not self.active:
            self.run_page.refresh_idle(issues, form)
        self.nav['run'].set_badge(self._run_badge())
        folder = self.result_folder()
        gallery = folder is not None and (folder / GALLERY_NAME).is_file()
        simple_dir = Path(str(folder) + '_简易版') if folder is not None else None
        simple_ok = simple_dir is not None and simple_dir.is_dir()
        self.nav_folder.set_enabled(folder is not None)
        self.nav_gallery.set_enabled(gallery)
        self.run_page.folder_button.state(['!disabled'] if folder is not None else ['disabled'])
        self.run_page.simple_button.state(['!disabled'] if simple_ok else ['disabled'])
        self.run_page.gallery_button.state(['!disabled'] if gallery else ['disabled'])

    def _run_badge(self):
        if self.active:
            if self.stats.total:
                return ('text', '%d/%d' % (self.stats.done, self.stats.total))
            return ('text', '准备中')
        state = self.run_page.state_name
        if state == 'done':
            counts = self.stats.counts
            if counts.get('failed') or counts.get('review') or counts.get('cancelled'):
                return ('dot', 'warn')
            return ('check',)
        if state == 'error':
            return ('dot', 'bad')
        return None

    # ── 图层与字段 ──────────────────────────────────────────────
    def _source_key(self):
        return clean_path(self.source.get()), self.encoding.get() or 'auto'

    def current_info(self):
        """当前路径与编码对应的读取结果；输入改变后失效。"""
        if self.source_info is not None and self._read_key == self._source_key():
            return self.source_info
        return None

    def source_fields(self):
        info = self.current_info()
        return list(info['fields']) if info else None

    def available_fields(self):
        return self.source_fields() or []

    def record_count(self):
        info = self.current_info()
        return info['count'] if info else None

    def source_error_current(self):
        return bool(self.source_error) and self._error_key == self._source_key()

    def source_state(self):
        """数据源卡片底部的状态行：(色调, 文字)。"""
        path = clean_path(self.source.get())
        if not path:
            return 'muted', '选择图层后自动读取字段与记录数。'
        if Path(path).suffix.lower() != '.shp':
            return 'bad', '请选择 .shp 文件。'
        if not Path(path).is_file():
            return 'bad', '找不到该SHP文件，请检查路径。'
        info = self.current_info()
        if info:
            return 'ok', '共 %d 条记录 · %d 个字段 · 编码 %s。无效几何会单独记录，不自动修复。' % (
                info['count'], len(info['fields']), str(info['encoding']).upper())
        if self.source_error_current():
            return 'bad', self.source_error
        return 'muted', '正在读取图层…'

    def _source_changed(self, *_args):
        self.schedule_refresh()
        if self._destroyed:
            return
        if self._read_job is not None:
            self.root.after_cancel(self._read_job)
        self._read_job = self.root.after(AUTO_READ_MS, self._auto_read)

    def _auto_read(self):
        self._read_job = None
        key = self._source_key()
        path = key[0]
        if not path or Path(path).suffix.lower() != '.shp' or not Path(path).is_file():
            self.schedule_refresh()
            return
        if key not in (self._read_key, self._error_key):
            self.read_fields(silent=True)

    def read_fields(self, silent=False):
        """读取图层字段与记录数。已选且仍存在的字段保留；换了新图层时空字段按建议填写。"""
        if self._read_job is not None:
            self.root.after_cancel(self._read_job)
            self._read_job = None
        key = self._source_key()
        path, encoding = key
        if not path:
            return False
        try:
            from parcel_dataset import inspect_source
            info = inspect_source(path, encoding)
        except Exception as error:  # 读取失败的原因直接展示
            self.source_info, self._read_key = None, None
            self.source_error = str(error) or error.__class__.__name__
            self._error_key = key
            self.suggested = {}
            self.schedule_refresh()
            if not silent:
                self.toast.show('无法读取图层', 'bad', 'alert')
            return False
        self.source_info, self._read_key = info, key
        self.source_error, self._error_key = '', None
        self.suggested = {name: value for name, value in (info.get('suggested') or {}).items()
                          if name in FIELD_KEYS and value}
        fields = list(info['fields'])
        new_layer = os.path.normcase(str(info['path'])) != os.path.normcase(str(self._fields_for or ''))
        for name, variable in self.field_vars.items():
            value = variable.get()
            if value and value in fields:
                continue
            if value or new_layer:
                variable.set(self.suggested.get(name) or '')
        self._fields_for = str(info['path'])
        self.schedule_refresh()
        if not silent:
            self.toast.show('已读取 %d 条记录、%d 个字段' % (info['count'], len(fields)))
        return True

    def reload_fields(self):
        return self.read_fields(silent=False)

    def encoding_changed(self):
        path = clean_path(self.source.get())
        if path and Path(path).is_file():
            self.read_fields(silent=True)

    # ── 选择文件 ────────────────────────────────────────────────
    def pick_source(self):
        path = filedialog.askopenfilename(parent=self.root, title='选择宗地面SHP', filetypes=[('Shapefile', '*.shp')],
                                          **initial_dir(self.source.get(), self.output.get()))
        if not path:
            return
        self.source.set(path)
        if not clean_path(self.output.get()):  # 默认把成果放在图层所在文件夹
            self.output.set(str(Path(path).parent))
        self.read_fields(silent=False)

    def pick_template(self):
        path = filedialog.askopenfilename(parent=self.root, title='选择DXF模板', filetypes=[('DXF', '*.dxf')],
                                          **initial_dir(self.template.get()))
        if path:
            self.template.set(path)

    def pick_output(self):
        path = filedialog.askdirectory(parent=self.root, title='选择成果父目录',
                                       **initial_dir(self.output.get(), self.source.get()))
        if path:
            self.output.set(path)

    def reset_template(self):
        self.template.set(default_template())
        self.toast.show('已恢复随附模板')

    def open_template_dir(self):
        tpl = clean_path(self.template.get()) or default_template()
        folder = Path(tpl).parent
        if not folder.is_dir():
            folder = Path(default_template()).parent
        return self.open_path(folder)

    def pick_neighbor_source(self):
        path = filedialog.askopenfilename(parent=self.root, title='选择邻宗/村组 SHP', filetypes=[('Shapefile', '*.shp')],
                                          **initial_dir(self.neighbor_source.get(), self.source.get()))
        if path:
            self.neighbor_source.set(path)

    def pick_fallback_neighbor(self):
        path = filedialog.askopenfilename(parent=self.root, title='选择兜底所有权底图 SHP', filetypes=[('Shapefile', '*.shp')],
                                          **initial_dir(self.fallback_neighbor_source.get(), self.neighbor_source.get(), self.source.get()))
        if path:
            self.fallback_neighbor_source.set(path)

    def pick_j1_anchor(self):
        path = filedialog.askopenfilename(parent=self.root, title='选择外部 J1 起点点状 SHP', filetypes=[('Shapefile', '*.shp')],
                                          **initial_dir(self.j1_anchor_source.get(), self.source.get()))
        if path:
            self.j1_anchor_source.set(path)

    def apply_preset(self):
        preset_id = self.preset.get() or 'generic'
        updated = apply_preset_to_form(self.form(), preset_id)
        self.apply_form(updated)
        label_map = {'generic': '标准通用（默认）', 'complex_enhanced': '复杂异形宗地增强', 'standard_national': '国标纯代码无模板'}
        self.toast.show('已切换方案：%s' % label_map.get(preset_id, preset_id))

    def pick_ledger(self):
        path = filedialog.askopenfilename(parent=self.root, title='选择属性台账 Excel', filetypes=[('Excel', '*.xlsx;*.xls')],
                                          **initial_dir(self.ledger_path.get(), self.source.get()))
        if path:
            self.ledger_path.set(path)

    def pick_accore(self):
        path = filedialog.askopenfilename(parent=self.root, title='选择 AutoCAD accoreconsole.exe', filetypes=[('可执行文件', '*.exe')],
                                          **initial_dir(self.accoreconsole_path.get()))
        if path:
            self.accoreconsole_path.set(path)

    def open_simple_output(self):
        folder = self.result_folder()
        if folder is None:
            self.toast.show('还没有成果文件夹', 'muted', 'info')
            return False
        simple = Path(str(folder) + '_简易版')
        if not simple.is_dir():
            self.toast.show('三件套目录尚未生成', 'muted', 'info')
            return False
        return self.open_path(simple)

    # ── 设置文件 ────────────────────────────────────────────────
    def save_settings(self):
        try:
            config = self.form().to_config(self.max_workers)
        except ValueError as error:
            self.attempted = True
            self.show_page('options')
            self.refresh()
            self.toast.show('请先修正出图选项', 'bad', 'alert')
            messagebox.showerror('无法保存设置', str(error), parent=self.root)
            return False
        path = filedialog.asksaveasfilename(parent=self.root, title='保存地区/字段设置', defaultextension='.json',
                                            filetypes=[('JSON', '*.json')], initialfile=SETTINGS_NAME,
                                            **initial_dir(self.output.get(), self.source.get()))
        if not path:
            return False
        try:
            Path(path).write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as error:
            messagebox.showerror('保存失败', str(error), parent=self.root)
            return False
        self.toast.show('设置已保存')
        return True

    def load_settings(self):
        path = filedialog.askopenfilename(parent=self.root, title='加载设置', filetypes=[('JSON', '*.json')])
        if path:
            return self.load_settings_file(path)
        return False

    def load_settings_file(self, path):
        try:
            config = json.loads(Path(path).read_text(encoding='utf-8-sig'))
            form = JobForm.from_config(config, base=self.form())
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as error:
            messagebox.showerror('设置无效', str(error), parent=self.root)
            return False
        self.apply_form(form)
        self.toast.show('已加载 %s' % Path(path).name)
        return True

    # ── 出图 ────────────────────────────────────────────────────
    def start(self):
        if self.active:
            return False
        self.attempted = True
        form = self.form()
        issues = self.collect_issues(form)
        if issues:
            self.refresh()
            first = issues[0]
            self.show_page(first.page)
            page = self.pages[first.page]
            self.root.after_idle(lambda: page.focus_issue(first.key))
            self.toast.show('还有 %d 项设置需要处理' % len(issues), 'warn', 'alert')
            return False
        config = form.to_config(self.max_workers)
        output = Path(config['output']) / ('宗地图成果_' + datetime.now().strftime('%Y%m%d_%H%M%S'))
        config['output'] = str(output)
        self.run_output = output
        self.stats = RunStats()
        self.active, self.stopping = True, False
        self.started_at = time.monotonic()
        self.run_page.begin()
        try:
            self.runner.start(config)
        except Exception as error:  # 线程未能启动
            self.active = False
            self.run_page.show_error(str(error))
            return False
        self.show_page('run')
        self.refresh()
        return True

    def stop(self):
        if not self.active or self.stopping:
            return
        self.stopping = True
        self.runner.stop()
        self.run_page.tick(self.stats, self._elapsed(), True)

    def _elapsed(self):
        return time.monotonic() - self.started_at if self.started_at is not None else 0.0

    def poll(self):
        """取回后台事件并更新界面；无论成功与否都安排下一次轮询（手动调用时不会产生重复的轮询链）。"""
        if self._poll_job is not None:
            try:
                self.root.after_cancel(self._poll_job)
            except tk.TclError:
                pass
        self._poll_job = None
        if self._destroyed:
            return
        try:
            for kind, payload in self.runner.drain():
                if kind == 'progress':
                    self.stats.add(payload)
                    self.run_page.add_result(payload['result'])
                elif kind == 'complete':
                    self._finished(payload)
                elif kind == 'error':
                    self._failed(payload)
                if self._destroyed:
                    return
            if self.active:
                self.run_page.tick(self.stats, self._elapsed(), self.stopping)
                self.nav['run'].set_badge(self._run_badge())
                if self.stats.total:
                    self._set_title('%d/%d · %s' % (self.stats.done, self.stats.total, TITLE))
            self.run_page.flush()
        finally:
            if not self._destroyed:
                self._poll_job = self.root.after(POLL_MS, self.poll)

    def _set_title(self, title):
        if title != self._title:
            self._title = title
            self.root.title(title)

    def _finished(self, result):
        self.active = self.stopping = False
        self.stats.finish(result.get('summary') or {})
        output = Path(result.get('output') or self.run_output)
        self.last_output = self.run_output = output
        self.run_page.finish(result, self.stats)
        self._set_title(TITLE)
        self.refresh()
        if self.close_when_done:
            self.destroy()

    def _failed(self, message):
        self.active = self.stopping = False
        self.run_page.show_error(message)
        self._set_title(TITLE)
        self.refresh()
        if self.close_when_done:
            self.destroy()
            return
        self.show_page('run')

    # ── 成果 ────────────────────────────────────────────────────
    def result_folder(self):
        """本次（或上次）成果文件夹；尚未创建时为 None。"""
        for folder in (self.run_output, self.last_output):
            if folder is not None and Path(folder).is_dir():
                return Path(folder)
        return None

    def open_path(self, path):
        try:
            launch(path)
        except (OSError, ValueError) as error:
            self.toast.show('无法打开：%s' % error, 'bad', 'alert')
            return False
        return True

    def open_output(self):
        folder = self.result_folder()
        if folder is None:
            self.toast.show('还没有成果文件夹', 'muted', 'info')
            return False
        return self.open_path(folder)

    def open_gallery(self):
        folder = self.result_folder()
        if folder is None or not (folder / GALLERY_NAME).is_file():
            self.toast.show('图库在出图完成后生成', 'muted', 'info')
            return False
        return self.open_path(folder / GALLERY_NAME)

    # ── 关闭 ────────────────────────────────────────────────────
    def close(self):
        if not self.active:
            self.destroy()
            return
        if self.close_when_done:
            return
        if messagebox.askyesno('正在出图', '要停止排队，并在正在进行的宗地完成后关闭窗口吗？', icon='warning',
                               parent=self.root):
            self.close_when_done = True
            self.stop()
            self.toast.show('当前宗地完成后自动关闭', 'muted', 'clock')

    def destroy(self):
        if self._destroyed:
            return
        self._destroyed = True
        try:  # 取消本窗口所有待执行的定时任务（轮询、自动读取、提示消失、动画），避免销毁后再触发
            pending = self.root.tk.splitlist(self.root.tk.call('after', 'info'))
        except tk.TclError:
            pending = ()
        for job in {*pending, self._refresh_job, self._read_job, self._poll_job} - {None}:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    # ── 布局自检 ────────────────────────────────────────────────
    def layout_report(self):
        """逐页检查关键控件在当前窗口内完整可见（设置页先滚动到控件处），供 --self-check 使用。"""
        root = self.root
        current = self.current
        root.update()
        pages, table_height = {}, 0
        for key in PAGES:
            self.show_page(key)
            root.update()
            page = self.pages[key]
            fits = True
            for widget in page.check_targets():
                if self._in_scroll(page, widget):
                    page.scroll.see(widget)
                    root.update()
                fits = self._visible(page, widget) and fits
            pages[key] = fits
            if key == 'run':
                table_height = self.table.winfo_height()
        side = all(self._visible(None, widget) for widget in (*self.nav.values(), self.nav_load, self.nav_save))
        for page in self.pages.values():
            if isinstance(page, SetupPage):
                page.scroll.canvas.yview_moveto(0)
        self.show_page(current or 'data')
        root.update()
        table_ok = table_height >= self.theme.px(120)
        return {'fits': all(pages.values()) and side and table_ok, 'pages': pages, 'sidebar': side,
                'table_height': table_height, 'scale': self.theme.scale,
                'default_size': list(self.default_size), 'min_size': list(self.min_size)}

    @staticmethod
    def _in_scroll(page, widget):
        return isinstance(page, SetupPage) and str(widget).startswith(str(page.scroll.body) + '.')

    def _visible(self, page, widget):
        root = self.root
        if not widget.winfo_ismapped():
            return False
        boxes = [(root.winfo_rootx(), root.winfo_rooty(), root.winfo_width(), root.winfo_height())]
        if page is not None and self._in_scroll(page, widget):
            canvas = page.scroll.canvas
            boxes.append((canvas.winfo_rootx(), canvas.winfo_rooty(), canvas.winfo_width(), canvas.winfo_height()))
        x, y, width, height = widget.winfo_rootx(), widget.winfo_rooty(), widget.winfo_width(), widget.winfo_height()
        return all(x >= left and y >= top and x + width <= left + box_w and y + height <= top + box_h
                   for left, top, box_w, box_h in boxes)
