"""设置页：数据源、字段对应、出图选项（偏白极简布局，次要扩展可折叠）。"""
import os
from pathlib import Path
from tkinter import ttk

from .presets import PRESET_CHOICES, PRESET_DESCRIPTIONS, active_module_badges
from .state import DPI_CHOICES, ENCODINGS, FIELD_INFO, clean_path, default_template, fid_summary, same_path
from .widgets import (Banner, Card, Chip, CollapsibleSection, FieldSelect, FormList, PathField, PlaceholderEntry,
                      ScrollArea, Segmented, StatusLine, Stepper, Switch, button, separator)

# 页面: (标题, 副标题, 侧栏图标)
PAGE_META = {
    'data': ('数据源', '选择目标宗地 SHP、模板文件与成果保存目录。', 'map'),
    'fields': ('字段对应', '将图层字段对应到宗地代码、权利人；面积始终按几何面积计算。', 'fields'),
    'options': ('出图选项', '配置宗地图图签、表格落款、AutoCAD 2004 DWG 导出与高级参数。', 'sliders'),
    'run': ('出图', '批量输出 AutoCAD 2004 DWG 宗地图、界址点成果表与地籍调查表。', 'play'),
}

TEMPLATE_EDIT_TIP = (
    '模板支持自定义修改：点击「打开模板目录」可直接用 CAD 编辑 data/模板.dxf 或用 Word 编辑 data/地籍调查表模板.docx。'
    '修改时请保留占位文字（宗地代码：、所在图幅号：、土地权利人：、宗地面积：、制图者：、审核者：、制图日期：、审核日期：、1:），系统会自动填入最新数据。'
)


class SetupPage(ttk.Frame):
    """设置页骨架：顶部提示横幅、可滚动白底卡片区、底部“上一步 / 继续”。"""

    key = ''
    step = 0
    next_text = '继续'

    def __init__(self, parent, app):
        super().__init__(parent, style='window.TFrame')
        self.app, self.theme = app, app.theme
        px = self.theme.px
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.targets = {}
        self.marks = {}
        self._banner_args = None
        self.banner = Banner(self, self.theme, 'window')
        self.banner.place_in(row=0, column=0, sticky='ew', pady=(0, px(12)), padx=(0, px(14)))
        self.scroll = ScrollArea(self, self.theme, 'window')
        self.scroll.grid(row=1, column=0, sticky='nsew')
        self.body = self.scroll.body
        self.body.columnconfigure(0, weight=1)
        self._row = 0
        self._footer()
        self.build()

    def build(self):
        raise NotImplementedError

    def add(self, widget, gap=8):
        widget.grid(row=self._row, column=0, sticky='ew', pady=(0, self.theme.px(gap)))
        self._row += 1
        return widget

    def _footer(self):
        theme, px = self.theme, self.theme.px
        separator(self, '#E5E7EB').grid(row=2, column=0, sticky='ew', padx=(0, px(14)))
        footer = ttk.Frame(self, style='window.TFrame')
        footer.grid(row=3, column=0, sticky='ew', pady=(px(12), 0), padx=(0, px(14)))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, text='第 %d 步，共 4 步' % self.step,
                  style=theme.label_style('caption', 'tertiary', 'window')).grid(row=0, column=0, sticky='w')
        self.back_button = None
        if self.step > 1:
            self.back_button = button(footer, theme, '上一步', self.app.previous_page, 'secondary', 'window',
                                      icon='chevron_left')
            self.back_button.grid(row=0, column=1, padx=(0, px(8)))
        self.next_button = button(footer, theme, self.next_text, self.app.next_page, 'primary', 'window',
                                  icon='chevron_right', compound='right')
        self.next_button.grid(row=0, column=2)

    def refresh(self, issues):
        attempted = self.app.attempted
        keys = {issue.key for issue in issues}
        for key, widget in self.marks.items():
            widget.set_invalid(attempted and key in keys)
        if attempted and issues:
            messages = list(dict.fromkeys(issue.message for issue in issues))
            self.show_banner('bad', '还有 %d 项需要处理' % len(messages), '\n'.join('• ' + text for text in messages))
        else:
            self.info_banner()

    def info_banner(self):
        self.show_banner(None)

    def show_banner(self, tone, title='', message='', action=None):
        args = (tone, title, message, action[0] if action else None)
        if args == self._banner_args:
            return
        self._banner_args = args
        if tone is None:
            self.banner.hide()
        else:
            self.banner.show(tone, title, message, action=action, closable=False)

    def focus_issue(self, key):
        widget = self.targets.get(key)
        if widget is None:
            return
        self.scroll.see(widget)
        widget.focus_set()

    def check_targets(self):
        return [*self.targets.values(), self.next_button]


# ── 第 1 步：数据源 ───────────────────────────────────────────────
class DataPage(SetupPage):
    key, step = 'data', 1

    def build(self):
        app, theme, px = self.app, self.theme, self.theme.px

        # 0. 模块化方案预设一键切换
        pcard = self.add(Card(self.body, theme, '出图方案预设（模块化策略一键切换）',
                              '可在「标准通用」与「复杂异形增强 / 国标无模板」间自由切换，单项参数亦可在下方与第 3 步独立微调',
                              'sliders', 'purple'))
        self.preset_seg = Segmented(pcard.body, theme, app.preset, PRESET_CHOICES, 'card',
                                    command=app.apply_preset, min_width=128)
        self.preset_seg.grid(row=0, column=0, sticky='w')
        self.preset_status = StatusLine(pcard.body, theme, 'card', wrap=720)
        self.preset_status.grid(row=1, column=0, sticky='ew', pady=(px(8), 0))

        # 1. 目标宗地 SHP
        card = self.add(Card(self.body, theme, '目标宗地 SHP', '支持二维或带 Z 坐标的面状 SHP（自动压平，需配套 .shx/.dbf/.prj）',
                             'map', 'blue'))
        body = card.body
        self.source_field = PathField(body, theme, app.source, '选择或粘贴 .shp 文件路径', app.pick_source)
        self.source_field.grid(row=0, column=0, sticky='ew')
        line = ttk.Frame(body, style='card.TFrame')
        line.grid(row=1, column=0, sticky='ew', pady=(px(10), 0))
        line.columnconfigure(3, weight=1)
        ttk.Label(line, text='字符编码', style=theme.label_style('body', 'primary', 'card')).grid(
            row=0, column=0, sticky='w', padx=(0, px(12)))
        self.encoding = Segmented(line, theme, app.encoding, ENCODINGS, 'card', command=app.encoding_changed,
                                  min_width=66)
        self.encoding.grid(row=0, column=1, sticky='w')
        self.reload_button = button(line, theme, '重新读取', app.reload_fields, 'plain', 'card', icon='reload')
        self.reload_button.grid(row=0, column=2, sticky='w', padx=(px(10), 0))
        separator(body).grid(row=2, column=0, sticky='ew', pady=px(10))
        self.source_status = StatusLine(body, theme)
        self.source_status.grid(row=3, column=0, sticky='ew')

        # 2. 出图模板（带模板可修改提示 + 打开模板目录）
        card = self.add(Card(self.body, theme, '出图模板（支持修改）', '默认使用内置 A4 标准模板（data/模板.dxf + 地籍调查表模板.docx）', 'template', 'indigo'))
        self.template_chip = Chip(card.accessory, theme, '随附模板', 'ok')
        self.template_chip.grid(row=0, column=0)
        self.template_field = PathField(card.body, theme, app.template, '选择 .dxf 模板文件', app.pick_template)
        self.template_field.grid(row=0, column=0, sticky='ew')
        line = ttk.Frame(card.body, style='card.TFrame')
        line.grid(row=1, column=0, sticky='ew', pady=(px(10), 0))
        line.columnconfigure(0, weight=1)
        self.template_status = StatusLine(line, theme)
        self.template_status.grid(row=0, column=0, sticky='ew')
        self.open_tpl_button = button(line, theme, '打开模板目录', app.open_template_dir, 'plain', 'card', icon='folder')
        self.open_tpl_button.grid(row=0, column=1, sticky='e', padx=(px(8), 0))
        self.reset_button = button(line, theme, '恢复随附模板', app.reset_template, 'plain', 'card', icon='reload')
        self.reset_button.grid(row=0, column=2, sticky='e', padx=(px(6), 0))
        separator(card.body).grid(row=2, column=0, sticky='ew', pady=(px(10), px(8)))
        self.template_tip = StatusLine(card.body, theme, 'card', wrap=700)
        self.template_tip.grid(row=3, column=0, sticky='ew')
        self.template_tip.set('accent', TEMPLATE_EDIT_TIP)

        # 3. 成果位置
        card = self.add(Card(self.body, theme, '成果输出目录', '每次运行将在该目录下自动创建带时间戳的成果文件夹及纯净三件套目录',
                             'folder', 'teal'))
        self.output_field = PathField(card.body, theme, app.output, '选择成果父目录', app.pick_output)
        self.output_field.grid(row=0, column=0, sticky='ew')
        self.output_status = StatusLine(card.body, theme)
        self.output_status.grid(row=1, column=0, sticky='ew', pady=(px(10), 0))

        # 4. 折叠扩展：双 SHP 邻宗、拓扑清洗、J1 起点与台账 Excel
        self.adapter_drawer = self.add(CollapsibleSection(
            self.body, theme,
            '可选扩展：双 SHP 邻宗 · 拓扑清洗 · 外部 J1 起点 · 台账 Excel',
            '单图层标准出图无需填写；跨图层补邻宗、拓扑缝合清洗、指定 J1 起点或挂接台账时展开',
            icon='import', tile='gray', expanded=False,
        ), gap=2)
        ad_body = self.adapter_drawer.body
        form = FormList(ad_body, theme, label_width=176)
        self.neighbor_field = PathField(ad_body, theme, app.neighbor_source, '可选：选择邻宗/村组面 SHP（须与主图层同投影）', app.pick_neighbor_source)
        form.add('邻宗 SHP 图层', self.neighbor_field, '双 SHP 模式自动校验坐标系并清洗 ≤5m² 擦边重叠', stretch=True)
        self.neighbor_enc = Segmented(ad_body, theme, app.neighbor_encoding, ENCODINGS, 'card', min_width=62)
        form.add('邻宗图层编码', self.neighbor_enc, '一般保持自动识别即可')
        self.topo_clean_mode = Segmented(
            ad_body, theme, app.topology_clean_mode,
            [('off', '关闭'), ('standard', '标准清洗'), ('standard_with_fallback', '清洗+兜底补漏')],
            'card', min_width=86,
        )
        form.add('邻宗拓扑清洗', self.topo_clean_mode, '自动合并同名邻宗、吸附平行夹缝与缝合 <50㎡ 封闭洞，绝不吞并真实敞开国有地')
        topo_num_box = ttk.Frame(ad_body, style='card.TFrame')
        ttk.Label(topo_num_box, text='夹缝环带', style=theme.label_style('body', 'secondary', 'card')).grid(row=0, column=0, padx=(0, px(4)))
        self.topo_gap_entry = PlaceholderEntry(topo_num_box, theme, app.topology_gap_tol_m, '3', width=5, justify='right')
        self.topo_gap_entry.grid(row=0, column=1)
        ttk.Label(topo_num_box, text='m   封闭洞上限', style=theme.label_style('body', 'secondary', 'card')).grid(row=0, column=2, padx=(px(4), px(4)))
        self.topo_hole_entry = PlaceholderEntry(topo_num_box, theme, app.topology_hole_max_m2, '50', width=6, justify='right')
        self.topo_hole_entry.grid(row=0, column=3)
        ttk.Label(topo_num_box, text='㎡', style=theme.label_style('body', 'secondary', 'card')).grid(row=0, column=4, padx=(px(4), 0))
        form.add('拓扑清洗阈值', topo_num_box, '仅在开启拓扑清洗时生效')
        self.fallback_nb_field = PathField(ad_body, theme, app.fallback_neighbor_source, '可选：全县/全镇兜底所有权底图 SHP（仅在仍有 >0.5m 缺口时补漏）', app.pick_fallback_neighbor)
        form.add('兜底所有权底图', self.fallback_nb_field, '仅「清洗+兜底补漏」模式下按需启用，不整库污染原邻宗', stretch=True)
        self.crs_shift_entry = PlaceholderEntry(ad_body, theme, app.neighbor_crs_shift_x, '0（无带号转36带填 36000000）', width=26)
        form.add('邻宗东坐标平移(m)', self.crs_shift_entry, '解决无带号与带带号 3 度带坐标系对齐（默认 0 不平移）')
        self.j1_anchor_field = PathField(ad_body, theme, app.j1_anchor_source, '可选：外部 J1 起点点状 SHP（自动旋转界址点顺序锚定 J1）', app.pick_j1_anchor)
        form.add('外部 J1 起点 SHP', self.j1_anchor_field, '留空按自动规则确定 J1；指定后自动吸附最近外环顶点为 J1', stretch=True)
        self.ledger_field = PathField(ad_body, theme, app.ledger_path, '可选：选择属性台账 .xlsx（按宗地代码唯一关联）', app.pick_ledger)
        form.add('属性台账 Excel', self.ledger_field, '按唯一宗地代码匹配补充权利人、坐落、建筑面积或手工四至', stretch=True)
        self.default_owner_entry = PlaceholderEntry(ad_body, theme, app.default_owner, '可留空；仅在 SHP/台账缺权利人时补充', width=28)
        form.add('默认权利人', self.default_owner_entry, '可配合下方覆写策略控制是否强制替换原权利人')
        self.owner_mode = Segmented(ad_body, theme, app.owner_override_mode,
                                    [('fill_empty', '仅填空缺'), ('force_override', '强制统一')], 'card', min_width=84)
        form.add('权利人覆写策略', self.owner_mode, '推荐「仅填空缺」，避免多权利人批次被意外覆盖')

        self.targets = {'source': self.source_field.entry, 'template': self.template_field.entry,
                        'output': self.output_field.entry}
        self.marks = {'source': self.source_field, 'template': self.template_field, 'output': self.output_field,
                      'neighbor_source': self.neighbor_field, 'fallback_neighbor_source': self.fallback_nb_field,
                      'j1_anchor_source': self.j1_anchor_field, 'ledger_path': self.ledger_field,
                      'topology_gap_tol_m': self.topo_gap_entry, 'topology_hole_max_m2': self.topo_hole_entry,
                      'neighbor_crs_shift_x': self.crs_shift_entry}

    def check_targets(self):
        return [self.source_field, self.encoding, self.template_field, self.output_field, self.next_button]

    def refresh(self, issues):
        super().refresh(issues)
        app = self.app
        cur_form = app.form()
        badges = active_module_badges(cur_form)
        pdesc = PRESET_DESCRIPTIONS.get(cur_form.preset, '')
        if badges:
            self.preset_status.set('accent', '当前已启用模块化功能：%s' % ' · '.join(badges))
        else:
            self.preset_status.set('muted', pdesc or '当前为标准通用极简模式。')
        self.source_status.set(*app.source_state())
        self.reload_button.state(['!disabled'] if clean_path(app.source.get()) else ['disabled'])

        template = clean_path(app.template.get())
        bundled = same_path(template, default_template())
        if not template:
            self.template_chip.set('未选择', 'muted')
            self.template_status.set('warn', '请选择 DXF 模板，或恢复随附模板。')
        elif not Path(template).is_file():
            self.template_chip.set('找不到', 'bad')
            self.template_status.set('bad', '模板文件不存在，请重新选择或恢复随附模板。')
        elif bundled:
            self.template_chip.set('随附模板', 'ok')
            self.template_status.set('ok', '使用随附标准 A4 模板（data/模板.dxf）。')
        else:
            self.template_chip.set('自定义', 'accent')
            self.template_status.set('muted', '自定义模板：%s' % Path(template).name)
        if bundled:
            self.reset_button.grid_remove()
        else:
            self.reset_button.grid()

        if (clean_path(app.neighbor_source.get()) or clean_path(app.ledger_path.get())
                or clean_path(app.fallback_neighbor_source.get()) or clean_path(app.j1_anchor_source.get())
                or str(app.default_owner.get() or '').strip()):
            self.adapter_drawer.set_expanded(True)

        output = clean_path(app.output.get())
        if not output:
            self.output_status.set('muted', '选择一个父目录，成果将按开始时间建立独立子文件夹。')
        elif Path(output).exists() and not Path(output).is_dir():
            self.output_status.set('bad', '该路径不是文件夹。')
        else:
            target = os.path.join(output, '宗地图成果_<开始时间>')
            if Path(output).is_dir():
                self.output_status.set('ok', '将保存至 %s（含纯净三件套 DWG 目录）' % target)
            else:
                self.output_status.set('muted', '将保存至 %s（自动创建）' % target)


# ── 第 2 步：字段对应 ─────────────────────────────────────────────
class FieldsPage(SetupPage):
    key, step = 'fields', 2

    def build(self):
        theme = self.theme
        self.chips = {}
        card = self.add(Card(self.body, theme, '必填字段', '权利人也可以改用下方村、组字段组合', 'fields', 'orange'))
        self._rows(card.body, ('parcel_id', 'owner'))
        card = self.add(Card(self.body, theme, '可选字段', '宗地面积始终以真实多边形几何面积为准', 'list', 'gray'))
        self._rows(card.body, ('area', 'village', 'group'))

        nb_card = self.add(Card(self.body, theme, '邻宗图层字段（仅双 SHP 模式）',
                                '仅当在「数据源」展开填写了邻宗 SHP 时生效', 'map', 'teal'))
        nb_form = FormList(nb_card.body, theme, label_width=210)
        self.nb_owner_entry = PlaceholderEntry(nb_card.body, theme, self.app.neighbor_owner_field,
                                               '留空自动识别（如 QLRMC / ZL / 村组）', width=24)
        nb_form.add('邻宗名称字段', self.nb_owner_entry, '单 SHP 模式下忽略此项')

        note = self.add(StatusLine(self.body, theme, 'window'), gap=0)
        note.set('muted', '临边宗地由实际几何接边自动识别；所有面积均按几何面积输出，不依赖属性字段且不加“图算”后缀。')

    def _rows(self, parent, keys):
        theme, px = self.theme, self.theme.px
        form = FormList(parent, theme, label_width=210)
        for key in keys:
            info = FIELD_INFO[key]
            control = ttk.Frame(parent, style='card.TFrame')
            chip = Chip(control, theme, '自动识别', 'accent', icon='check')
            chip.grid(row=0, column=0, padx=(0, px(8)))
            chip.grid_remove()
            select = FieldSelect(control, theme, self.app.field_vars[key], required=info.required, width=24)
            select.grid(row=0, column=1)
            caption = '仅作对照参考；成图与表格统一按真实几何面积输出' if key == 'area' else info.caption
            form.add(info.title, control, caption)
            self.chips[key] = chip
            self.app.field_boxes[key] = select
            self.targets[key] = select
            self.marks[key] = select

    def refresh(self, issues):
        super().refresh(issues)
        app = self.app
        fields = app.available_fields()
        for key, box in app.field_boxes.items():
            if box.fields != fields:
                box.set_fields(fields)
            value = app.field_vars[key].get()
            if value and value == app.suggested.get(key):
                self.chips[key].grid()
            else:
                self.chips[key].grid_remove()

    def info_banner(self):
        app = self.app
        go = ('前往数据源', lambda: app.show_page('data'))
        if app.available_fields():
            self.show_banner(None)
        elif app.source_error_current():
            self.show_banner('bad', '无法读取图层字段', app.source_error, go)
        else:
            self.show_banner('accent', '尚未读取图层字段', '在“数据源”中选择目标宗地 SHP 后，字段列表会自动载入。', go)


# ── 第 3 步：出图选项 ─────────────────────────────────────────────
class OptionsPage(SetupPage):
    key, step, next_text = 'options', 3, '前往出图'

    def build(self):
        app, theme, px = self.app, self.theme, self.theme.px

        # 1. 宗地图图签（动态占位）
        card = self.add(Card(self.body, theme, '宗地图图签信息（可按需修改）',
                             '出图时自动填入 data/模板.dxf 底部图签区；模板亦可随时自定义编辑', 'template', 'indigo'))
        form = FormList(card.body, theme)
        self.dxf_drawer = PlaceholderEntry(card.body, theme, app.dxf_drawer, '输入制图人姓名（可留空）', width=24)
        form.add('制图者', self.dxf_drawer, '填入模板「制图者：」位置')
        self.dxf_reviewer = PlaceholderEntry(card.body, theme, app.dxf_reviewer, '输入审核人姓名（可留空）', width=24)
        form.add('审核者', self.dxf_reviewer, '填入模板「审核者：」位置')
        self.dxf_draw_date = PlaceholderEntry(card.body, theme, app.dxf_draw_date, '如 YYYY年MM月DD日（可留空）', width=24)
        form.add('制图日期', self.dxf_draw_date, '填入模板「制图日期：」位置')
        self.dxf_review_date = PlaceholderEntry(card.body, theme, app.dxf_review_date, '如 YYYY年MM月DD日（可留空）', width=24)
        form.add('审核日期', self.dxf_review_date, '填入模板「审核日期：」位置')
        self.dxf_survey_note = PlaceholderEntry(card.body, theme, app.dxf_survey_note, '如 YYYY年MM月解析法测图（可留空）', width=28)
        form.add('测图说明', self.dxf_survey_note, '替换模板左下角测图方式备注，留空则不输出该行')

        # 2. 界址点表与地籍调查表
        card = self.add(Card(self.body, theme, '界址点表与地籍调查表',
                             '自动导出 A4 分页界址点成果表 (.xlsx) 与地籍调查表 (.docx)', 'doc', 'purple'))
        form = FormList(card.body, theme)
        self.jzd_coord_decimals = Segmented(card.body, theme, app.jzd_coord_decimals,
                                            [('2', '2 位'), ('3', '3 位')], 'card', min_width=64)
        form.add('坐标小数位', self.jzd_coord_decimals, '控制 x、y 坐标精度，默认 2 位')
        self.jzd_edge_decimals = Segmented(card.body, theme, app.jzd_edge_decimals,
                                           [('2', '2 位'), ('3', '3 位')], 'card', min_width=64)
        form.add('边长小数位', self.jzd_edge_decimals, '控制相邻界址点边长精度，默认 2 位')
        self.jzd_preparer = PlaceholderEntry(card.body, theme, app.jzd_preparer, '可留空', width=20)
        form.add('界址点表制表人', self.jzd_preparer, '每页底部左侧“制表：”')
        self.jzd_reviewer = PlaceholderEntry(card.body, theme, app.jzd_reviewer, '可留空', width=20)
        form.add('界址点表校审人', self.jzd_reviewer, '每页底部中间“校审：”')
        self.jzd_date = PlaceholderEntry(card.body, theme, app.jzd_date, '如 YYYY年MM月DD日（可留空）', width=24)
        form.add('制表日期', self.jzd_date, '每页底部右侧日期')
        self.djdcb_marker = ttk.Combobox(card.body, textvariable=app.djdcb_marker, state='readonly', width=14,
                                         values=('无标志', '瓷标志', '钢钉', '水泥桩', '石灰桩', '喷涂', '其他'))
        form.add('界标种类', self.djdcb_marker, '地籍调查表标示表默认勾选列')
        self.djdcb_line = ttk.Combobox(card.body, textvariable=app.djdcb_line, state='readonly', width=14,
                                       values=('两点连线', '围墙', '墙壁', '栅栏', '铁丝网', '滴水线', '路涯线', '其他'))
        form.add('界址线类别', self.djdcb_line, '地籍调查表标示表默认勾选类别')
        self.djdcb_unit = PlaceholderEntry(card.body, theme, app.djdcb_unit, '输入调查单位名称（可留空）', width=26)
        form.add('调查单位', self.djdcb_unit, '打印在地籍调查表封面')
        self.djdcb_date = PlaceholderEntry(card.body, theme, app.djdcb_date, '如 YYYY年MM月DD日（可留空）', width=24)
        form.add('调查时间', self.djdcb_date, '打印在地籍调查表封面（左对齐）')

        # 3. DWG 交付与隔离规则
        card = self.add(Card(self.body, theme, 'DWG 交付与质量隔离（免装 AutoCAD）',
                             '内置独立 ODA 引擎转出 AutoCAD 2004 DWG（AC1018，零问号中文兼容，无需对方安装 AutoCAD），无中间 DXF 残留', 'cpu', 'green'))
        form = FormList(card.body, theme)
        self.require_dwg = Switch(card.body, theme, app.require_dwg)
        form.add('强制输出 2004 DWG 并删 DXF', self.require_dwg, '推荐开启：由内置转换引擎统一转为 AC1018 DWG 并自动清除全部中间 DXF')
        self.simple_export = Switch(card.body, theme, app.simple_export)
        form.add('导出纯净分户三件套目录', self.simple_export, '每宗独立子目录放 DWG/XLSX/DOCX；失败图单独隔离进「待人工修改」')

        # 3A. 折叠：制图与标注策略（模块 2 & 3）
        self.carto_drawer = self.add(CollapsibleSection(
            self.body, theme,
            '制图与标注策略（抽稀 · 邻宗摆正 · 防刷屏 · 四至 · 隐号）',
            '面向复杂/异形宗地可按需开启自适应抽稀、扇区视觉居中摆正、同名防刷屏去重与视觉外法向四至',
            icon='map', tile='blue', expanded=False,
        ))
        cbody = self.carto_drawer.body
        cform = FormList(cbody, theme)
        self.thinning_mode = Segmented(
            cbody, theme, app.thinning_mode,
            [('fixed', '固定容差'), ('adaptive', '自适应双控'), ('none', '不抽稀')],
            'card', min_width=76,
        )
        cform.add('界址点抽稀策略', self.thinning_mode, '「自适应双控」自动挑选容差满足目标点数与面积误差上限')
        adapt_box = ttk.Frame(cbody, style='card.TFrame')
        ttk.Label(adapt_box, text='上限点数', style=theme.label_style('body', 'secondary', 'card')).grid(row=0, column=0, padx=(0, px(4)))
        self.adaptive_max_pts = PlaceholderEntry(adapt_box, theme, app.adaptive_max_pts, '100', width=6, justify='right')
        self.adaptive_max_pts.grid(row=0, column=1)
        ttk.Label(adapt_box, text='点   面积误差≤', style=theme.label_style('body', 'secondary', 'card')).grid(row=0, column=2, padx=(px(4), px(4)))
        self.adaptive_max_err = PlaceholderEntry(adapt_box, theme, app.adaptive_max_area_err_pct, '1.5', width=5, justify='right')
        self.adaptive_max_err.grid(row=0, column=3)
        ttk.Label(adapt_box, text='%', style=theme.label_style('body', 'secondary', 'card')).grid(row=0, column=4, padx=(px(2), 0))
        cform.add('自适应抽稀目标', adapt_box, '仅「自适应双控」模式生效（小宗地常用 100 点，大宗地可用 200 点）')

        self.owner_style = Segmented(
            cbody, theme, app.owner_label_style,
            [('classic', '经典贴边'), ('sector_centered', '扇区视觉居中')],
            'card', min_width=96,
        )
        cform.add('邻宗标注摆正风格', self.owner_style, '「扇区视觉居中」在 10mm J 点环外用 polylabel 平衡摆放，避让分界线')
        self.owner_dedup = Segmented(
            cbody, theme, app.owner_dedup_mode,
            [('off', '完整标注'), ('smart_cap', '智能合并防刷屏')],
            'card', min_width=96,
        )
        cform.add('同名邻宗去重策略', self.owner_dedup, '防止弯曲库岸/多段接触时同一村组刷屏叠字，同时完整保留真实国有土地开口')
        self.four_sides_mode = Segmented(
            cbody, theme, app.four_sides_mode,
            [('robust', '极值带统计'), ('visual_normal', '视觉外法向投票')],
            'card', min_width=96,
        )
        cform.add('宗地四至推算算法', self.four_sides_mode, '深凹库湾或 L/U 型异形宗地推荐「视觉外法向投票」')
        self.point_density_mode = Segmented(
            cbody, theme, app.point_label_density_mode,
            [('all', '全量显示'), ('thin_dense', '过密留圈隐号')],
            'card', min_width=96,
        )
        cform.add('过密界址点号显示', self.point_density_mode, '「过密留圈隐号」保留全部圆圈与表内坐标，仅隐藏过密中间点号（强保 J1 与分界点）')
        dense_box = ttk.Frame(cbody, style='card.TFrame')
        self.dense_j_dist = PlaceholderEntry(dense_box, theme, app.dense_j_min_dist_mm, '4.6', width=6, justify='right')
        self.dense_j_dist.grid(row=0, column=0)
        ttk.Label(dense_box, text='毫米（纸面最小点号间距）', style=theme.label_style('body', 'secondary', 'card')).grid(row=0, column=1, padx=(px(6), 0))
        cform.add('隐号触发间距', dense_box, '仅开启「过密留圈隐号」时生效')
        self.pb_lineweight = Segmented(
            cbody, theme, app.parcel_boundary_lineweight,
            [('30', '标准 (0.30mm)'), ('50', '加粗 (0.50mm)')],
            'card', min_width=102,
        )
        cform.add('宗地红线线宽', self.pb_lineweight, '复杂背景或 A3 出图推荐加粗红线')
        self.uncovered_label_entry = PlaceholderEntry(cbody, theme, app.uncovered_owner_label, '国有土地', width=18)
        cform.add('未覆盖外边界默认名', self.uncovered_label_entry, '外边界无邻宗覆盖时的默认标注文字')

        # 3B. 折叠：调查表引擎、板块与权属默认项（模块 5）
        self.doc_drawer = self.add(CollapsibleSection(
            self.body, theme,
            '调查表引擎、可选板块与权属元数据默认项',
            '自由切换「模板保真填充」或「内置国标纯代码排版」，并按需启用宗地草图、附界址点表与权属默认字段',
            icon='doc', tile='purple', expanded=False,
        ))
        dbody = self.doc_drawer.body
        dform = FormList(dbody, theme)
        self.djdcb_engine = Segmented(
            dbody, theme, app.djdcb_engine,
            [('template', '外部模板填充'), ('standard', '国标纯代码排版')],
            'card', min_width=104,
        )
        dform.add('调查表生成引擎', self.djdcb_engine, '「国标纯代码排版」零外部 Word 模板依赖，采用固定列宽与纯宋体规范')
        self.area_mode = Segmented(
            dbody, theme, app.area_mode,
            [('geometry', '几何实测面积'), ('attribute', '属性/台账面积')],
            'card', min_width=104,
        )
        dform.add('宗地面积口径', self.area_mode, '推荐几何实测面积；二者差超 1% 时自动记录告警')
        self.djdcb_anchor_j1 = Switch(dbody, theme, app.djdcb_anchor_j1)
        dform.add('界址签章表 J1 闭环锚定', self.djdcb_anchor_j1, '开启后外环签章表强制从 J1 起、以 J1 收尾（跨 J1 自动拆分首尾两段）')
        self.djdcb_line_pos = Segmented(
            dbody, theme, app.djdcb_line_pos,
            [('内', '内'), ('中', '中'), ('外', '外')],
            'card', min_width=48,
        )
        dform.add('界址线位置', self.djdcb_line_pos, '国标纯代码调查表标示表「界址线位置」默认勾选列')
        self.djdcb_todo_mode = Segmented(
            dbody, theme, app.djdcb_todo_mode,
            [('blank', '直接留空'), ('mark', '红色【待补】')],
            'card', min_width=92,
        )
        dform.add('缺项显示方式', self.djdcb_todo_mode, '国标纯代码调查表中未填字段的展示方式')
        self.djdcb_include_sketch = Switch(dbody, theme, app.djdcb_include_sketch_map)
        dform.add('附「宗地草图」页', self.djdcb_include_sketch, '在国标纯代码调查表签章表后嵌入宗地草图')
        self.djdcb_sketch_mode = Segmented(
            dbody, theme, app.djdcb_sketch_map_mode,
            [('inner_frame', '内图廓高清裁剪'), ('full_map', '完整图幅预览')],
            'card', min_width=104,
        )
        dform.add('宗地草图样式', self.djdcb_sketch_mode, '推荐「内图廓高清裁剪」（去除外框标题与图签，按真实比例嵌入）')
        self.djdcb_include_jzd = Switch(dbody, theme, app.djdcb_include_jzd_appendix)
        dform.add('末尾附「界址点成果表」', self.djdcb_include_jzd, '在国标纯代码调查表末页附全部界址点坐标（35 点/页，无压字）')
        self.jzd_show_bf = Switch(dbody, theme, app.jzd_show_building_footprint)
        dform.add('界址点表含「建筑占地」栏', self.jzd_show_bf, '在独立界址点成果表 .xlsx 表头增加「建筑占地(平方米)」行')

        meta_specs = (
            ('meta_ownership', '所有权人（默认）', '如 国家 / XX村农民集体'),
            ('meta_owner_type', '权利人类型（默认）', '如 事业单位 / 农民集体'),
            ('meta_owner_id_no', '统一社会信用代码', '权利人证件号（不回退给法人）'),
            ('meta_right_type', '权利类型（默认）', '如 国有建设用地使用权'),
            ('meta_right_nature', '权利性质（默认）', '如 划拨 / 出让'),
            ('meta_right_setting', '权利设定方式', '如 地表 / 地上 / 地下'),
            ('meta_land_use', '批准/实际用途', '如 农村宅基地 / 公共管理与公共服务用地'),
            ('meta_land_use_code', '地类编码', '如 0702 / 0801'),
            ('meta_legal_rep', '法定代表人（默认）', '台账未填时生效'),
            ('meta_legal_rep_phone', '联系电话（默认）', '台账未填时生效'),
        )
        self.meta_entries = {}
        for attr, lbl, ph in meta_specs:
            ent = PlaceholderEntry(dbody, theme, app.meta_vars[attr], ph, width=26)
            dform.add(lbl, ent, '国标调查表全局默认项，台账有值时自动以台账为准')
            self.meta_entries[attr] = ent

        # 3C. 折叠：扩展格式导出（模块 6）
        self.export_drawer = self.add(CollapsibleSection(
            self.body, theme,
            '扩展格式导出（矢量宗地图 PDF · 内图廓高清图 · 打印合集 · 汇总表）',
            '除三件套外，按需同步输出 100% 矢量 A4/A3 PDF、带书签批量打印合集与高速 Excel 汇总核对表',
            icon='export', tile='teal', expanded=False,
        ))
        ebody = self.export_drawer.body
        eform = FormList(ebody, theme)
        self.export_vector_pdf = Segmented(
            ebody, theme, app.export_vector_pdf,
            [('off', '关闭'), ('A4', 'A4 竖版'), ('A3', 'A3 竖版')],
            'card', min_width=76,
        )
        eform.add('同步导出矢量宗地图 PDF', self.export_vector_pdf, '直接由 DXF 输出 100% 矢量 PDF（同时拷贝至纯净分户目录）')
        self.export_inner_png = Switch(ebody, theme, app.export_inner_png)
        eform.add('导出内图廓高清 PNG', self.export_inner_png, '另存去除外部标题图签的 180×200 内图廓高清图（<宗地>_框内.png）')
        self.export_pdf_bundle = Switch(ebody, theme, app.export_pdf_bundle)
        eform.add('生成批量打印合集 PDF', self.export_pdf_bundle, '将全部矢量宗地图 PDF 按宗地书签合并为单份打印合集（需开启矢量 PDF）')
        self.export_summary_xlsx = Switch(ebody, theme, app.export_summary_xlsx)
        eform.add('生成批次汇总核对表 XLSX', self.export_summary_xlsx, '汇总全批次宗地代码、权利人、面积、比例尺、点数、四至与告警数')

        # 4. 折叠：高级参数与 DWG 转换器路径
        self.advanced_drawer = self.add(CollapsibleSection(
            self.body, theme,
            '高级参数（出图 FID · 进程数 · 抽稀 · DPI · 备用转换器路径）',
            '常规整库批量出图保持默认即可',
            icon='sliders', tile='gray', expanded=False,
        ), gap=2)
        adv = self.advanced_drawer.body
        form = FormList(adv, theme)
        oids_box = ttk.Frame(adv, style='card.TFrame')
        oids_box.columnconfigure(0, weight=1)
        self.oids_entry = PlaceholderEntry(oids_box, theme, app.oids, '留空出图全部有效面，例如 0-5,18,20')
        self.oids_entry.grid(row=0, column=0, sticky='ew')
        self.oids_status = StatusLine(oids_box, theme)
        self.oids_status.grid(row=1, column=0, sticky='ew', pady=(px(4), 0))
        form.add('出图 FID 范围', oids_box, '从 0 开始按源要素 FID 筛选', stretch=True)

        self.workers = Stepper(adv, theme, app.workers, 1, app.max_workers, 1, width=4)
        form.add('并行进程数', self.workers, '建议 8–%d（自动按核心数匹配）' % app.max_workers)

        self.j_font_mode = Segmented(
            adv, theme, app.j_font_mode,
            [('auto', '自动（随比例尺）'), ('manual', '手动（2.0/1.6mm）')],
            'card', min_width=108,
        )
        form.add('界址点 J 字高策略', self.j_font_mode,
                 '默认按比例尺自动匹配清晰字高（≤1:2000 为 2.0/1.6mm，1:15000 为 1.5/1.2mm，>1:25000 为 1.3/1.1mm），兼顾观感与排版速度')

        tol_box = ttk.Frame(adv, style='card.TFrame')
        self.tolerance = Stepper(tol_box, theme, app.tolerance, 0, 30, .5, width=4, decimals=1)
        self.tolerance.grid(row=0, column=0)
        ttk.Label(tol_box, text='毫米', style=theme.label_style('body', 'secondary', 'card')).grid(
            row=0, column=1, padx=(px(8), 0))
        form.add('点号抽稀', tol_box, '按纸面容差抽稀界址点（红线永不抽稀）')

        bs_box = ttk.Frame(adv, style='card.TFrame')
        ttk.Label(bs_box, text='1 :', style=theme.label_style('body', 'secondary', 'card')).grid(
            row=0, column=0, padx=(0, px(8)))
        self.base_scale = PlaceholderEntry(bs_box, theme, app.base_scale, '4000', width=8, justify='right')
        self.base_scale.grid(row=0, column=1)
        form.add('模板基准比例', bs_box, 'DXF 模板图框对应的比例尺分母')

        self.previews = Switch(adv, theme, app.previews)
        form.add('生成 PNG 预览', self.previews, '用于软件内缩略图与离线网页图库查看')
        self.dpi = Segmented(adv, theme, app.dpi, [(value, value) for value in DPI_CHOICES], 'card', min_width=54)
        form.add('预览分辨率（DPI）', self.dpi, '越高越清晰')
        self.inline = Switch(adv, theme, app.inline)
        form.add('图库内嵌图片', self.inline, 'HTML 图库内嵌图片，便于离线查看')
        self.accore_field = PathField(adv, theme, app.accoreconsole_path, '留空默认使用内置 ODA 引擎（无需安装 CAD）', app.pick_accore)
        form.add('自定义 DWG 转换器（可选）', self.accore_field, '留空即可；仅需强制改用外部 ODAFileConverter 或 AutoCAD accoreconsole 时指定', stretch=True)

        self.targets = {'jzd_coord_decimals': self.jzd_coord_decimals,
                        'jzd_edge_decimals': self.jzd_edge_decimals,
                        'dxf_drawer': self.dxf_drawer, 'djdcb_unit': self.djdcb_unit}
        self.marks = {'oids': self.oids_entry, 'base_scale': self.base_scale,
                      'accoreconsole_path': self.accore_field,
                      'adaptive_max_pts': self.adaptive_max_pts,
                      'adaptive_max_area_err_pct': self.adaptive_max_err,
                      'dense_j_min_dist_mm': self.dense_j_dist}

    def check_targets(self):
        return [self.dxf_drawer, self.jzd_coord_decimals, self.jzd_edge_decimals,
                self.require_dwg, self.simple_export, self.next_button]

    def refresh(self, issues):
        super().refresh(issues)
        app = self.app
        self.oids_status.set(*fid_summary(app.oids.get(), app.record_count()))
        values = [str(value) for value in DPI_CHOICES]
        current = app.dpi.get().strip()
        if current.isdigit() and current not in values:
            values = sorted(values + [current], key=int)
        self.dpi.set_options([(value, value) for value in values])
        previews = bool(app.previews.get())
        self.dpi.set_enabled(previews)
        self.inline.state(['!disabled'] if previews else ['disabled'])
        if str(app.oids.get() or '').strip() or clean_path(app.accoreconsole_path.get()):
            self.advanced_drawer.set_expanded(True)
