"""界面状态（不依赖 Tk，可单独测试）。

- JobForm：界面表单 ↔ 批次设置 JSON（格式与旧版界面保存的完全一致）及输入检查；
- fid_summary：源 FID 输入的实时解读；
- ResultRow / RunStats：结果行与运行统计（进度、剩余时间）。
"""
from dataclasses import dataclass, field, replace
import os
from pathlib import Path

from batch_engine import parse_oids, recommended_workers
from runtime_paths import resource_root

FIELD_KEYS = ('parcel_id', 'owner', 'area', 'village', 'group')
ENCODINGS = (('auto', '自动'), ('UTF-8', 'UTF-8'), ('GB18030', 'GB18030'), ('GBK', 'GBK'))
DPI_CHOICES = (150, 180, 200, 300)
PAGES = ('data', 'fields', 'options', 'run')

# (JobForm 属性名, adapter.defaults 键名)
META_DEFAULT_PAIRS = (
    ('meta_ownership', 'ownership'),
    ('meta_owner_type', 'owner_type'),
    ('meta_owner_id_no', 'owner_id_no'),
    ('meta_owner_address', 'owner_address'),
    ('meta_right_type', 'right_type'),
    ('meta_right_nature', 'right_nature'),
    ('meta_right_setting', 'right_setting'),
    ('meta_land_source_cert', 'land_source_cert'),
    ('meta_land_use', 'land_use'),
    ('meta_land_use_code', 'land_use_code'),
    ('meta_legal_rep', 'legal_rep'),
    ('meta_legal_rep_id_type', 'legal_rep_id_type'),
    ('meta_legal_rep_phone', 'legal_rep_phone'),
    ('meta_location', 'location'),
)


@dataclass(frozen=True)
class FieldInfo:
    title: str
    caption: str
    required: bool


FIELD_INFO = {
    'parcel_id': FieldInfo('宗地代码', '用于图名、文件名与出图清单', True),
    'owner': FieldInfo('完整权利人名称', '本宗与临边的权利人名称', True),
    'area': FieldInfo('宗地面积', '留空时按几何图算面积', False),
    'village': FieldInfo('村名称', '指定村、组字段时优先组合为权利人名称', False),
    'group': FieldInfo('组名称', '与村名称组合使用', False),
}


def default_template():
    return str(resource_root() / 'data/模板.dxf')


def clean_path(text):
    """去掉首尾空白和资源管理器“复制为路径”带的引号。"""
    text = (text or '').strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in '"\'':
        text = text[1:-1].strip()
    return text


def same_path(first, second):
    """两个路径是否指向同一位置（Windows 下不区分大小写）；任一为空时为 False。"""
    first, second = clean_path(first), clean_path(second)
    if not first or not second:
        return False
    try:
        first, second = Path(first).resolve(), Path(second).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return os.path.normcase(str(first)) == os.path.normcase(str(second))


def _plain_number(value):
    """5.0 → '5'，2.5 → '2.5'。"""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


@dataclass(frozen=True)
class Issue:
    page: str
    key: str
    message: str


def friendly_oid_error(error):
    text = str(error)
    if 'invalid literal' in text or 'not enough values' in text:
        return 'FID 只能包含数字、逗号、空格和连字符，例如 10,11,96-110。'
    return text


@dataclass
class JobForm:
    source: str = ''
    encoding: str = 'auto'
    template: str = field(default_factory=default_template)
    output: str = ''
    fields: dict = field(default_factory=lambda: {key: '' for key in FIELD_KEYS})
    oids: str = ''
    workers: str = field(default_factory=lambda: str(recommended_workers()))
    tolerance: str = '5'
    base_scale: str = '4000'
    dpi: str = '180'
    previews: bool = True
    inline: bool = True
    jzd_preparer: str = ''
    jzd_reviewer: str = ''
    jzd_date: str = ''
    jzd_coord_decimals: str = '2'
    jzd_edge_decimals: str = '2'
    djdcb_marker: str = '无标志'
    djdcb_line: str = '两点连线'
    djdcb_unit: str = ''
    djdcb_date: str = ''
    dxf_drawer: str = ''
    dxf_reviewer: str = ''
    dxf_draw_date: str = ''
    dxf_review_date: str = ''
    dxf_survey_note: str = ''
    neighbor_source: str = ''
    neighbor_encoding: str = 'auto'
    neighbor_owner_field: str = ''
    ledger_path: str = ''
    default_owner: str = ''
    owner_override_mode: str = 'fill_empty'
    require_dwg: bool = True
    accoreconsole_path: str = ''
    simple_export: bool = True
    # ── 模块化预设与策略开关（默认值保持与 V2 原版完全一致） ──
    preset: str = 'generic'
    # 模块 1：邻宗拓扑清洗、兜底补漏与带号平移
    topology_clean_mode: str = 'off'
    topology_gap_tol_m: str = '3'
    topology_hole_max_m2: str = '50'
    fallback_neighbor_source: str = ''
    neighbor_crs_shift_x: str = '0'
    # 模块 2：抽稀策略、外部 J1 起点与过密点号显示
    thinning_mode: str = 'fixed'
    adaptive_max_pts: str = '100'
    adaptive_max_area_err_pct: str = '1.5'
    scale_margin_factor: str = '1.0'
    j1_anchor_source: str = ''
    j_font_mode: str = 'auto'
    point_label_density_mode: str = 'all'
    dense_j_min_dist_mm: str = '4.6'
    # 模块 3：邻宗摆正、防刷屏去重、四至与红线
    owner_label_style: str = 'classic'
    owner_dedup_mode: str = 'off'
    four_sides_mode: str = 'robust'
    uncovered_owner_label: str = '国有土地'
    parcel_boundary_lineweight: str = '30'
    # 模块 5：双引擎调查表、板块、面积口径与权属默认项
    area_mode: str = 'geometry'
    jzd_show_building_footprint: bool = False
    djdcb_engine: str = 'template'
    djdcb_line_pos: str = '中'
    djdcb_anchor_j1: bool = False
    djdcb_todo_mode: str = 'blank'
    djdcb_include_sketch_map: bool = False
    djdcb_sketch_map_mode: str = 'inner_frame'
    djdcb_include_jzd_appendix: bool = False
    meta_ownership: str = ''
    meta_owner_type: str = ''
    meta_owner_id_no: str = ''
    meta_owner_address: str = ''
    meta_right_type: str = ''
    meta_right_nature: str = ''
    meta_right_setting: str = ''
    meta_land_source_cert: str = ''
    meta_land_use: str = ''
    meta_land_use_code: str = ''
    meta_legal_rep: str = ''
    meta_legal_rep_id_type: str = ''
    meta_legal_rep_phone: str = ''
    meta_location: str = ''
    # 模块 6：扩展格式交付
    export_vector_pdf: str = 'off'
    export_inner_png: bool = False
    export_pdf_bundle: bool = False
    export_summary_xlsx: bool = False

    # ── 数值 ────────────────────────────────────────────────────
    def workers_value(self, maximum=None):
        maximum = maximum or recommended_workers()
        try:
            value = int(str(self.workers).strip())
        except ValueError:
            value = None
        if value is None or not 1 <= value <= maximum:
            raise ValueError('并行进程数应在1至%d之间。' % maximum)
        return value

    def tolerance_value(self):
        try:
            value = float(str(self.tolerance).strip())
        except ValueError:
            value = None
        if value is None or value != value or not 0 <= value <= 30:
            raise ValueError('抽稀纸面尺度应在0至30毫米之间。')
        return value

    def base_scale_value(self):
        try:
            value = int(str(self.base_scale).strip())
        except ValueError:
            value = None
        if value is None or value <= 0:
            raise ValueError('模板基准比例应为正整数，例如 4000。')
        return value

    def dpi_value(self):
        try:
            value = int(str(self.dpi).strip())
        except ValueError:
            value = None
        if value is None or not 100 <= value <= 600:
            raise ValueError('预览DPI应在100至600之间。')
        return value

    def coord_decimals_value(self):
        try:
            value = int(str(self.jzd_coord_decimals).strip())
        except ValueError:
            value = None
        if value not in (2, 3):
            raise ValueError('坐标小数位仅支持 2 位或 3 位。')
        return value

    def edge_decimals_value(self):
        try:
            value = int(str(self.jzd_edge_decimals).strip())
        except ValueError:
            value = None
        if value not in (2, 3):
            raise ValueError('边长小数位仅支持 2 位或 3 位。')
        return value

    def topology_gap_tol_value(self):
        try:
            value = float(str(self.topology_gap_tol_m or '3').strip())
        except ValueError:
            value = None
        if value is None or value != value or not 0.1 <= value <= 50.0:
            raise ValueError('邻宗清洗环带宽度应在 0.1 至 50 米之间。')
        return value

    def topology_hole_max_value(self):
        try:
            value = float(str(self.topology_hole_max_m2 or '50').strip())
        except ValueError:
            value = None
        if value is None or value != value or not 0.0 <= value <= 5000.0:
            raise ValueError('封闭碎洞缝合面积上限应在 0 至 5000 平方米之间。')
        return value

    def neighbor_crs_shift_x_value(self):
        try:
            value = float(str(self.neighbor_crs_shift_x or '0').strip())
        except ValueError:
            value = None
        if value is None or value != value:
            raise ValueError('邻宗东坐标平移值必须为有效数字（例如 0 或 36000000）。')
        return value

    def adaptive_max_pts_value(self):
        try:
            value = int(str(self.adaptive_max_pts or '100').strip())
        except ValueError:
            value = None
        if value is None or not 10 <= value <= 2000:
            raise ValueError('自适应抽稀目标点数上限应在 10 至 2000 之间。')
        return value

    def adaptive_max_area_err_value(self):
        try:
            value = float(str(self.adaptive_max_area_err_pct or '1.5').strip())
        except ValueError:
            value = None
        if value is None or value != value or not 0.1 <= value <= 20.0:
            raise ValueError('自适应抽稀面积误差上限应在 0.1% 至 20% 之间。')
        return value

    def dense_j_min_dist_value(self):
        try:
            value = float(str(self.dense_j_min_dist_mm or '4.6').strip())
        except ValueError:
            value = None
        if value is None or value != value or not 1.0 <= value <= 30.0:
            raise ValueError('过密点号隐藏最小间距应在 1 至 30 毫米之间。')
        return value

    # ── 检查 ────────────────────────────────────────────────────
    def issues(self, source_fields=None, max_workers=None):
        """按页面顺序列出未完成或无效的输入。source_fields 为已读取图层的字段列表。"""
        found = []
        add = lambda page, key, message: found.append(Issue(page, key, message))
        source = clean_path(self.source)
        if not source:
            add('data', 'source', '请选择宗地面SHP。')
        elif Path(source).suffix.lower() != '.shp':
            add('data', 'source', '请选择 .shp 文件。')
        elif not Path(source).is_file():
            add('data', 'source', '找不到该SHP文件，请重新选择。')
        template = clean_path(self.template)
        if not template or not Path(template).is_file():
            add('data', 'template', 'DXF模板不存在。')
        output = clean_path(self.output)
        if not output:
            add('data', 'output', '请选择成果父目录。')
        elif Path(output).exists() and not Path(output).is_dir():
            add('data', 'output', '成果父目录不是文件夹。')
        nb_src = clean_path(self.neighbor_source)
        if nb_src:
            if Path(nb_src).suffix.lower() != '.shp':
                add('data', 'neighbor_source', '邻宗图层请选择 .shp 文件。')
            elif not Path(nb_src).is_file():
                add('data', 'neighbor_source', '找不到指定的邻宗 SHP 文件。')
        fb_src = clean_path(self.fallback_neighbor_source)
        if fb_src:
            if Path(fb_src).suffix.lower() != '.shp':
                add('data', 'fallback_neighbor_source', '兜底所有权底图请选择 .shp 文件。')
            elif not Path(fb_src).is_file():
                add('data', 'fallback_neighbor_source', '找不到指定的兜底所有权底图 SHP 文件。')
        j1_src = clean_path(self.j1_anchor_source)
        if j1_src:
            if Path(j1_src).suffix.lower() != '.shp':
                add('data', 'j1_anchor_source', '外部 J1 起点图层请选择 .shp 文件。')
            elif not Path(j1_src).is_file():
                add('data', 'j1_anchor_source', '找不到指定的外部 J1 起点 SHP 文件。')
        ledger = clean_path(self.ledger_path)
        if ledger:
            if Path(ledger).suffix.lower() not in ('.xlsx', '.xls'):
                add('data', 'ledger_path', '属性台账请选择 .xlsx Excel 文件。')
            elif not Path(ledger).is_file():
                add('data', 'ledger_path', '找不到指定的属性台账 Excel 文件。')
        accore = clean_path(self.accoreconsole_path)
        if accore and not Path(accore).is_file():
            add('options', 'accoreconsole_path', '指定的外部 DWG 转换器路径不存在。')
        fields = self.fields
        if not fields.get('parcel_id'):
            add('fields', 'parcel_id', '请选择宗地代码字段。')
        if not any(fields.get(key) for key in ('owner', 'village', 'group')):
            add('fields', 'owner', '请选择权利人或村组字段。')
        if source_fields is not None:
            for key in FIELD_KEYS:
                name = fields.get(key)
                if name and name not in source_fields:
                    add('fields', key, '字段“%s”不在当前图层中。' % name)
        try:
            parse_oids(self.oids)
        except ValueError as error:
            add('options', 'oids', friendly_oid_error(error))
        for key, check in (('workers', lambda: self.workers_value(max_workers)), ('tolerance', self.tolerance_value),
                           ('base_scale', self.base_scale_value), ('dpi', self.dpi_value),
                           ('jzd_coord_decimals', self.coord_decimals_value),
                           ('jzd_edge_decimals', self.edge_decimals_value),
                           ('topology_gap_tol_m', self.topology_gap_tol_value),
                           ('topology_hole_max_m2', self.topology_hole_max_value),
                           ('neighbor_crs_shift_x', self.neighbor_crs_shift_x_value),
                           ('adaptive_max_pts', self.adaptive_max_pts_value),
                           ('adaptive_max_area_err_pct', self.adaptive_max_area_err_value),
                           ('dense_j_min_dist_mm', self.dense_j_min_dist_value)):
            try:
                check()
            except ValueError as error:
                page = 'data' if key in ('topology_gap_tol_m', 'topology_hole_max_m2', 'neighbor_crs_shift_x') else 'options'
                add(page, key, str(error))
        return found

    # ── 设置 JSON ───────────────────────────────────────────────
    def to_config(self, max_workers=None):
        """生成与旧版界面相同结构的批次设置；数值无效时抛出 ValueError。"""
        fields = {key: (self.fields.get(key) or None) for key in FIELD_KEYS}
        fields['owner_id'] = None
        jzd_table = {
            'preparer': str(self.jzd_preparer or '').strip(),
            'reviewer': str(self.jzd_reviewer or '').strip(),
            'table_date': str(self.jzd_date or '').strip(),
            'coord_decimals': self.coord_decimals_value(),
            'edge_decimals': self.edge_decimals_value(),
        }
        if self.jzd_show_building_footprint:
            jzd_table['show_building_footprint'] = True

        djdcb_cfg = {
            'marker_type': str(self.djdcb_marker or '无标志').strip() or '无标志',
            'line_type': str(self.djdcb_line or '两点连线').strip() or '两点连线',
            'survey_unit': str(self.djdcb_unit or '').strip(),
            'survey_date': str(self.djdcb_date or '').strip(),
        }
        if self.djdcb_engine != 'template':
            djdcb_cfg['engine'] = self.djdcb_engine
        if self.djdcb_line_pos != '中':
            djdcb_cfg['line_pos'] = self.djdcb_line_pos
        if self.djdcb_anchor_j1:
            djdcb_cfg['anchor_j1'] = True
        if self.djdcb_todo_mode != 'blank':
            djdcb_cfg['todo_mode'] = self.djdcb_todo_mode
        if self.djdcb_include_sketch_map:
            djdcb_cfg['include_sketch_map'] = True
            djdcb_cfg['sketch_map_mode'] = self.djdcb_sketch_map_mode
        if self.djdcb_include_jzd_appendix:
            djdcb_cfg['include_jzd_appendix'] = True

        defaults_map = {'owner': str(self.default_owner or '').strip()}
        for attr_name, cfg_key in META_DEFAULT_PAIRS:
            val = str(getattr(self, attr_name, '') or '').strip()
            if val:
                defaults_map[cfg_key] = val

        adapter_cfg = {
            'neighbor_source': clean_path(self.neighbor_source),
            'neighbor_encoding': self.neighbor_encoding or 'auto',
            'neighbor_owner_field': str(self.neighbor_owner_field or '').strip(),
            'ledger_path': clean_path(self.ledger_path),
            'area_mode': self.area_mode if self.area_mode in ('geometry', 'attribute') else 'geometry',
            'owner_override_mode': self.owner_override_mode if self.owner_override_mode in ('fill_empty', 'force_override') else 'fill_empty',
            'defaults': defaults_map,
        }
        if self.topology_clean_mode != 'off':
            adapter_cfg['topology_clean_mode'] = self.topology_clean_mode
            adapter_cfg['topology_gap_tol_m'] = self.topology_gap_tol_value()
            adapter_cfg['topology_hole_max_m2'] = self.topology_hole_max_value()
        if clean_path(self.fallback_neighbor_source):
            adapter_cfg['fallback_neighbor_source'] = clean_path(self.fallback_neighbor_source)
        if abs(self.neighbor_crs_shift_x_value()) > 1e-9:
            adapter_cfg['neighbor_crs_shift_x'] = self.neighbor_crs_shift_x_value()
        if clean_path(self.j1_anchor_source):
            adapter_cfg['j1_anchor_source'] = clean_path(self.j1_anchor_source)
        if str(self.uncovered_owner_label or '国有土地').strip() != '国有土地':
            adapter_cfg['uncovered_owner_label'] = str(self.uncovered_owner_label).strip()

        cfg = {
            'sources': [{'path': clean_path(self.source), 'encoding': self.encoding, 'fields': fields,
                         'oids': self.oids}],
            'template': clean_path(self.template),
            'output': clean_path(self.output),
            'template_base_scale': self.base_scale_value(),
            'workers': self.workers_value(max_workers),
            'paper_tolerance_mm': self.tolerance_value(),
            'preview_dpi': self.dpi_value(),
            'previews': bool(self.previews),
            'inline_images': bool(self.inline),
            'jzd_table': jzd_table,
            'djdcb': djdcb_cfg,
            'dxf_title_block': {
                'drawer': str(self.dxf_drawer or '').strip(),
                'reviewer': str(self.dxf_reviewer or '').strip(),
                'draw_date': str(self.dxf_draw_date or '').strip(),
                'review_date': str(self.dxf_review_date or '').strip(),
                'survey_note': str(self.dxf_survey_note or '').strip(),
            },
            'adapter': adapter_cfg,
            'require_dwg': bool(self.require_dwg),
            'accoreconsole_path': clean_path(self.accoreconsole_path),
            'simple_export': bool(self.simple_export),
            'resume': True,
        }

        draw_opts = {}
        if self.thinning_mode != 'fixed':
            draw_opts['thinning_mode'] = self.thinning_mode
        if self.thinning_mode == 'adaptive':
            draw_opts['adaptive_max_pts'] = self.adaptive_max_pts_value()
            draw_opts['adaptive_max_area_err_pct'] = self.adaptive_max_area_err_value()
        if self.j_font_mode == 'manual':
            draw_opts['j_font_mode'] = 'manual'
        if self.point_label_density_mode != 'all':
            draw_opts['point_label_density_mode'] = self.point_label_density_mode
            draw_opts['dense_j_min_dist_mm'] = self.dense_j_min_dist_value()
        if self.owner_label_style != 'classic':
            draw_opts['owner_label_style'] = self.owner_label_style
        if self.owner_dedup_mode != 'off':
            draw_opts['owner_dedup_mode'] = self.owner_dedup_mode
        if self.four_sides_mode != 'robust':
            draw_opts['four_sides_mode'] = self.four_sides_mode
        if str(self.uncovered_owner_label or '国有土地').strip() != '国有土地':
            draw_opts['uncovered_owner_label'] = str(self.uncovered_owner_label).strip()
        if str(self.parcel_boundary_lineweight or '30').strip() != '30':
            draw_opts['parcel_boundary_lineweight'] = int(str(self.parcel_boundary_lineweight).strip())
        try:
            smf = float(str(self.scale_margin_factor or '1.0').strip())
        except ValueError:
            smf = 1.0
        if smf > 1.0 + 1e-6:
            draw_opts['scale_margin_factor'] = smf
        if draw_opts:
            cfg['drawing_options'] = draw_opts

        extras = {}
        if str(self.export_vector_pdf or 'off').upper() in ('A4', 'A3'):
            extras['export_vector_pdf'] = str(self.export_vector_pdf).upper()
        if self.export_inner_png:
            extras['export_inner_png'] = True
        if self.export_pdf_bundle:
            extras['export_pdf_bundle'] = True
        if self.export_summary_xlsx:
            extras['export_summary_xlsx'] = True
        if extras:
            cfg['export_extras'] = extras
        if self.preset and self.preset != 'generic':
            cfg['preset'] = self.preset
        return cfg

    @classmethod
    def from_config(cls, config, base=None):
        """读取保存的设置；缺少的键沿用 base（当前界面值）。"""
        if not isinstance(config, dict) or not config.get('sources'):
            raise ValueError('设置文件缺少 sources。')
        source = config['sources'][0]
        if not isinstance(source, dict) or 'path' not in source:
            raise ValueError('设置文件中的 sources[0] 缺少 path。')
        form = replace(base) if base is not None else cls()
        form.fields = dict(form.fields)
        form.source = str(source['path'] or '')
        form.encoding = str(source.get('encoding') or 'auto')
        saved = source.get('fields') or {}
        form.fields = {key: str(saved.get(key) or '') for key in FIELD_KEYS}
        oids = source.get('oids')
        if isinstance(oids, (list, tuple)):
            oids = ','.join(str(value) for value in oids)
        form.oids = str(oids or '')
        if 'output' in config:
            form.output = str(config.get('output') or '')
        for key, attribute in (('template', 'template'), ('workers', 'workers'), ('preview_dpi', 'dpi'),
                               ('paper_tolerance_mm', 'tolerance'), ('template_base_scale', 'base_scale')):
            if key in config:
                setattr(form, attribute, _plain_number(config[key]) if attribute != 'template' else str(config[key]))
        if 'previews' in config:
            form.previews = bool(config['previews'])
        if 'inline_images' in config:
            form.inline = bool(config['inline_images'])
        jzd_cfg = config.get('jzd_table')
        if isinstance(jzd_cfg, dict):
            if 'preparer' in jzd_cfg:
                form.jzd_preparer = str(jzd_cfg.get('preparer') or '')
            if 'reviewer' in jzd_cfg:
                form.jzd_reviewer = str(jzd_cfg.get('reviewer') or '')
            if 'table_date' in jzd_cfg:
                form.jzd_date = str(jzd_cfg.get('table_date') or '')
            if 'coord_decimals' in jzd_cfg:
                form.jzd_coord_decimals = _plain_number(jzd_cfg['coord_decimals'])
            if 'edge_decimals' in jzd_cfg:
                form.jzd_edge_decimals = _plain_number(jzd_cfg['edge_decimals'])
            if 'show_building_footprint' in jzd_cfg:
                form.jzd_show_building_footprint = bool(jzd_cfg['show_building_footprint'])
        djdcb_cfg = config.get('djdcb')
        if isinstance(djdcb_cfg, dict):
            if 'marker_type' in djdcb_cfg:
                form.djdcb_marker = str(djdcb_cfg.get('marker_type') or '无标志')
            if 'line_type' in djdcb_cfg:
                form.djdcb_line = str(djdcb_cfg.get('line_type') or '两点连线')
            if 'survey_unit' in djdcb_cfg:
                form.djdcb_unit = str(djdcb_cfg.get('survey_unit') or '')
            if 'survey_date' in djdcb_cfg:
                form.djdcb_date = str(djdcb_cfg.get('survey_date') or '')
            if djdcb_cfg.get('engine') in ('template', 'standard'):
                form.djdcb_engine = djdcb_cfg['engine']
            if djdcb_cfg.get('line_pos') in ('内', '中', '外'):
                form.djdcb_line_pos = djdcb_cfg['line_pos']
            if 'anchor_j1' in djdcb_cfg:
                form.djdcb_anchor_j1 = bool(djdcb_cfg['anchor_j1'])
            if djdcb_cfg.get('todo_mode') in ('blank', 'mark'):
                form.djdcb_todo_mode = djdcb_cfg['todo_mode']
            if 'include_sketch_map' in djdcb_cfg:
                form.djdcb_include_sketch_map = bool(djdcb_cfg['include_sketch_map'])
            if djdcb_cfg.get('sketch_map_mode') in ('inner_frame', 'full_map'):
                form.djdcb_sketch_map_mode = djdcb_cfg['sketch_map_mode']
            if 'include_jzd_appendix' in djdcb_cfg:
                form.djdcb_include_jzd_appendix = bool(djdcb_cfg['include_jzd_appendix'])
        if 'simple_export' in config:
            form.simple_export = bool(config['simple_export'])
        if 'require_dwg' in config:
            form.require_dwg = bool(config['require_dwg'])
        if 'accoreconsole_path' in config:
            form.accoreconsole_path = str(config.get('accoreconsole_path') or '')
        tb_cfg = config.get('dxf_title_block')
        if isinstance(tb_cfg, dict):
            if 'drawer' in tb_cfg:
                form.dxf_drawer = str(tb_cfg.get('drawer') or '')
            if 'reviewer' in tb_cfg:
                form.dxf_reviewer = str(tb_cfg.get('reviewer') or '')
            if 'draw_date' in tb_cfg:
                form.dxf_draw_date = str(tb_cfg.get('draw_date') or '')
            if 'review_date' in tb_cfg:
                form.dxf_review_date = str(tb_cfg.get('review_date') or '')
            if 'survey_note' in tb_cfg:
                form.dxf_survey_note = str(tb_cfg.get('survey_note') or '')
        ad_cfg = config.get('adapter')
        if isinstance(ad_cfg, dict):
            if 'neighbor_source' in ad_cfg:
                form.neighbor_source = str(ad_cfg.get('neighbor_source') or '')
            if 'neighbor_encoding' in ad_cfg:
                form.neighbor_encoding = str(ad_cfg.get('neighbor_encoding') or 'auto')
            if 'neighbor_owner_field' in ad_cfg:
                form.neighbor_owner_field = str(ad_cfg.get('neighbor_owner_field') or '')
            if 'ledger_path' in ad_cfg:
                form.ledger_path = str(ad_cfg.get('ledger_path') or '')
            if 'owner_override_mode' in ad_cfg:
                mode = str(ad_cfg.get('owner_override_mode') or 'fill_empty')
                form.owner_override_mode = mode if mode in ('fill_empty', 'force_override') else 'fill_empty'
            if ad_cfg.get('area_mode') in ('geometry', 'attribute'):
                form.area_mode = ad_cfg['area_mode']
            if ad_cfg.get('topology_clean_mode') in ('off', 'standard', 'standard_with_fallback'):
                form.topology_clean_mode = ad_cfg['topology_clean_mode']
            if 'topology_gap_tol_m' in ad_cfg:
                form.topology_gap_tol_m = _plain_number(ad_cfg['topology_gap_tol_m'])
            if 'topology_hole_max_m2' in ad_cfg:
                form.topology_hole_max_m2 = _plain_number(ad_cfg['topology_hole_max_m2'])
            if 'fallback_neighbor_source' in ad_cfg:
                form.fallback_neighbor_source = str(ad_cfg.get('fallback_neighbor_source') or '')
            if 'neighbor_crs_shift_x' in ad_cfg:
                form.neighbor_crs_shift_x = _plain_number(ad_cfg['neighbor_crs_shift_x'])
            if 'j1_anchor_source' in ad_cfg:
                form.j1_anchor_source = str(ad_cfg.get('j1_anchor_source') or '')
            if 'uncovered_owner_label' in ad_cfg and str(ad_cfg.get('uncovered_owner_label') or '').strip():
                form.uncovered_owner_label = str(ad_cfg['uncovered_owner_label']).strip()
            defs = ad_cfg.get('defaults')
            if isinstance(defs, dict):
                if 'owner' in defs:
                    form.default_owner = str(defs.get('owner') or '')
                for attr_name, cfg_key in META_DEFAULT_PAIRS:
                    if cfg_key in defs:
                        setattr(form, attr_name, str(defs.get(cfg_key) or ''))
        draw_opts = config.get('drawing_options')
        if isinstance(draw_opts, dict):
            if draw_opts.get('thinning_mode') in ('fixed', 'none', 'adaptive'):
                form.thinning_mode = draw_opts['thinning_mode']
            if 'scale_margin_factor' in draw_opts:
                form.scale_margin_factor = _plain_number(draw_opts['scale_margin_factor'])
            if 'adaptive_max_pts' in draw_opts:
                form.adaptive_max_pts = _plain_number(draw_opts['adaptive_max_pts'])
            if 'adaptive_max_area_err_pct' in draw_opts:
                form.adaptive_max_area_err_pct = _plain_number(draw_opts['adaptive_max_area_err_pct'])
            if draw_opts.get('j_font_mode') in ('auto', 'manual'):
                form.j_font_mode = draw_opts['j_font_mode']
            if draw_opts.get('point_label_density_mode') in ('all', 'thin_dense'):
                form.point_label_density_mode = draw_opts['point_label_density_mode']
            if 'dense_j_min_dist_mm' in draw_opts:
                form.dense_j_min_dist_mm = _plain_number(draw_opts['dense_j_min_dist_mm'])
            if draw_opts.get('owner_label_style') in ('classic', 'sector_centered'):
                form.owner_label_style = draw_opts['owner_label_style']
            if draw_opts.get('owner_dedup_mode') in ('off', 'smart_cap'):
                form.owner_dedup_mode = draw_opts['owner_dedup_mode']
            if draw_opts.get('four_sides_mode') in ('robust', 'visual_normal'):
                form.four_sides_mode = draw_opts['four_sides_mode']
            if 'uncovered_owner_label' in draw_opts and str(draw_opts.get('uncovered_owner_label') or '').strip():
                form.uncovered_owner_label = str(draw_opts['uncovered_owner_label']).strip()
            if 'parcel_boundary_lineweight' in draw_opts:
                form.parcel_boundary_lineweight = _plain_number(draw_opts['parcel_boundary_lineweight'])
        extras = config.get('export_extras')
        if isinstance(extras, dict):
            pdf_v = str(extras.get('export_vector_pdf') or 'off').upper()
            form.export_vector_pdf = pdf_v if pdf_v in ('A4', 'A3') else 'off'
            if 'export_inner_png' in extras:
                form.export_inner_png = bool(extras['export_inner_png'])
            if 'export_pdf_bundle' in extras:
                form.export_pdf_bundle = bool(extras['export_pdf_bundle'])
            if 'export_summary_xlsx' in extras:
                form.export_summary_xlsx = bool(extras['export_summary_xlsx'])
        if 'preset' in config:
            form.preset = str(config.get('preset') or 'generic')
        return form


# ── FID 预览 ──────────────────────────────────────────────────────
def compact_ranges(ids, limit=8):
    """[10, 11, 12, 20] → '10–12, 20'。"""
    ids = sorted(set(ids))
    parts, start, previous = [], None, None
    for value in ids:
        if start is None:
            start = previous = value
        elif value == previous + 1:
            previous = value
        else:
            parts.append((start, previous))
            start = previous = value
    if start is not None:
        parts.append((start, previous))
    text = ['%d' % a if a == b else ('%d, %d' % (a, b) if b == a + 1 else '%d–%d' % (a, b)) for a, b in parts]
    if len(text) > limit:
        return ', '.join(text[:limit]) + ' …'
    return ', '.join(text)


def fid_summary(text, record_count=None):
    """返回 (色调, 说明)。色调：muted/ok/warn/bad。"""
    try:
        ids = parse_oids(text)
    except ValueError as error:
        return 'bad', friendly_oid_error(error)
    if ids is None:
        if record_count is None:
            return 'muted', '将出图全部有效面。'
        return 'muted', '将出图全部有效面（图层共 %d 条记录）。' % record_count
    if not ids:
        return 'warn', '没有选中任何 FID。'
    message = '将出图 %d 宗：%s' % (len(ids), compact_ranges(ids))
    if record_count is not None:
        outside = [value for value in ids if value >= record_count]
        if outside:
            return 'warn', message + '；其中 %d 个超出图层范围（0–%d），会记为失败。' % (len(outside), max(0, record_count - 1))
    return 'ok', message


# ── 结果与统计 ────────────────────────────────────────────────────
STATUS = {
    'ok': ('已生成', 'ok'),
    'review': ('需复核', 'warn'),
    'failed': ('失败', 'bad'),
    'cancelled': ('已停止', 'muted'),
}


def format_duration(seconds):
    if seconds is None:
        return '—'
    seconds = max(0.0, float(seconds))
    if seconds < 10:
        return '%.1f 秒' % seconds
    if seconds < 60:
        return '%d 秒' % round(seconds)
    minutes, rest = divmod(int(round(seconds)), 60)
    if minutes < 60:
        return '%d 分 %02d 秒' % (minutes, rest)
    hours, minutes = divmod(minutes, 60)
    return '%d 小时 %02d 分' % (hours, minutes)


def clock_text(seconds):
    """计时器显示：0:05、12:30、1:02:03。"""
    seconds = max(0, int(seconds or 0))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return '%d:%02d:%02d' % (hours, minutes, seconds)
    return '%d:%02d' % (minutes, seconds)


def _ratio(done, expected):
    if done is None and expected is None:
        return '—'
    return '%s/%s' % ('-' if done is None else done, '-' if expected is None else expected)


@dataclass
class ResultRow:
    number: int
    oid: int
    parcel_id: str
    stem: str
    status: str
    seconds: float = 0.0
    cached: bool = False
    error: str = ''
    j_placed: int = None
    j_expected: int = None
    mandatory_j: int = None
    dividers: int = None
    owner_covered: int = None
    owner_expected: int = None
    scale: int = None
    circle_overlaps: int = None
    red_crossings: int = None
    draft_saved: bool = False

    @classmethod
    def from_result(cls, result):
        return cls(number=int(result.get('number', 0)), oid=result.get('oid'), parcel_id=str(result.get('parcel_id', '') or ''),
                   stem=str(result.get('stem', '') or ''), status=result.get('status', 'failed'),
                   seconds=float(result.get('seconds') or 0), cached=bool(result.get('cached')),
                   error=str(result.get('error_summary') or result.get('error', '') or ''), j_placed=result.get('J_placed'),
                   j_expected=result.get('J_expected'), mandatory_j=result.get('mandatory_J'),
                   dividers=result.get('dividers'), owner_covered=result.get('owner_covered'),
                   owner_expected=result.get('owner_expected'), scale=result.get('scale'),
                   circle_overlaps=result.get('circle_overlaps'), red_crossings=result.get('red_crossings'),
                   draft_saved=bool(result.get('draft_saved')))

    @property
    def status_text(self):
        if self.draft_saved:return '待人工修改'
        return STATUS.get(self.status, (self.status, 'muted'))[0]

    @property
    def tone(self):
        return STATUS.get(self.status, (self.status, 'muted'))[1]

    @property
    def j_text(self):
        return _ratio(self.j_placed, self.j_expected)

    @property
    def owners_text(self):
        return _ratio(self.owner_covered, self.owner_expected)

    @property
    def seconds_text(self):
        return '%.1f 秒' % self.seconds

    @property
    def generated(self):
        return self.status in ('ok', 'review') or self.draft_saved

    def notes(self):
        """需复核/失败的原因（简短）。"""
        if self.status in ('failed', 'cancelled'):
            return [self.error or ('已停止' if self.status == 'cancelled' else '生成失败')]
        notes = []
        if self.j_expected is not None and self.j_placed is not None and self.j_placed < self.j_expected:
            notes.append('J 未放 %d 个' % (self.j_expected - self.j_placed))
        if self.owner_expected is not None and self.owner_covered is not None and self.owner_covered < self.owner_expected:
            notes.append('临边名称未放 %d 个' % (self.owner_expected - self.owner_covered))
        return notes

    def files(self, output):
        output = Path(output)
        return {'dwg': output / (self.stem + '.dwg'),
                'png': output / (self.stem + '.png'),
                'dxf': output / (self.stem + '.dxf'),
                'xlsx': output / (self.stem + '.界址点成果表.xlsx'),
                'docx': output / (self.stem + '.地籍调查表.docx'),
                'csv': output / (self.stem + '.界址点.csv'),
                'log': output / '日志' / (self.stem + '.log')}

    def matches(self, view):
        if view == 'review':
            return self.status == 'review'
        if view == 'failed':
            return self.status in ('failed', 'cancelled')
        return True


class RunStats:
    """一次出图的进度与计数。"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.total = None
        self.done = 0
        self.elapsed = 0.0
        self.counts = {key: 0 for key in STATUS}
        self.summary = None

    def add(self, event):
        self.done = int(event['done'])
        self.total = int(event['total'])
        self.elapsed = float(event.get('seconds') or 0)
        status = event['result'].get('status')
        self.counts[status] = self.counts.get(status, 0) + 1

    def finish(self, summary):
        self.summary = summary
        self.elapsed = float(summary.get('seconds') or self.elapsed)
        self.total = int(summary.get('requested', self.total or 0))
        generated, review = int(summary.get('generated', 0)), int(summary.get('review', 0))
        self.counts = {'ok': generated - review, 'review': review, 'failed': int(summary.get('failed', 0)),
                       'cancelled': int(summary.get('cancelled', 0))}

    @property
    def fraction(self):
        return self.done / self.total if self.total else 0.0

    def remaining(self):
        if not self.total or not self.done or self.done >= self.total or self.elapsed <= 0:
            return None
        return self.elapsed / self.done * (self.total - self.done)
