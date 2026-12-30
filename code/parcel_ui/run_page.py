"""出图页：进度总览（圆环、计数、计时）、结果表与所选宗地的详情栏。"""
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from . import tokens as T
from .assets import png_data
from .state import STATUS, ResultRow, clock_text, fid_summary, format_duration
from .widgets import Banner, Card, Chip, EmptyState, ProgressRing, ScrollArea, Segmented, StatusLine, button

# 结果表列：(键, 标题, 宽度, 对齐, 拉伸)；“状态”在树列 #0（圆点 + 文字）
COLUMNS = (
    ('parcel', '宗地代码', 170, 'w', False),
    ('fid', '源 FID', 64, 'e', False),
    ('j', '界址点 J', 80, 'center', False),
    ('owners', '临边名称', 80, 'center', False),
    ('seconds', '耗时', 70, 'e', False),
)
VIEWS = (('all', '全部'), ('review', '需复核'), ('failed', '失败'))
EMPTY_TEXT = {
    'all': ('还没有结果', '开始出图后，每完成一宗就会出现在这里。'),
    'running': ('正在出图', '第一宗完成后就会出现在这里。'),
    'review': ('没有需复核的宗地', 'J 或临边名称未全部放下时需复核；点圈相交只作信息显示。'),
    'failed': ('没有失败的宗地', '生成失败或停止排队的宗地会列在这里。'),
}
INSPECTOR_MIN_BODY = 800  # 结果区宽于此值（逻辑像素）时显示右侧详情栏
THUMB_SIZE = (T.INSPECTOR_WIDTH - 16, 230)


class RunPage(ttk.Frame):
    key = 'run'

    def __init__(self, parent, app):
        super().__init__(parent, style='window.TFrame')
        self.app, self.theme = app, app.theme
        px = self.theme.px
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        self.rows = {}      # 序号 → ResultRow
        self.raw = {}       # 序号 → 引擎原始结果
        self.shown = []     # 当前筛选下、按序号排列的序号
        self.view = tk.StringVar(self, 'all')
        self.selected = None
        self.sort_key = 'number'
        self.sort_reverse = False
        self.state_name = 'idle'  # idle / preparing / running / done / error
        self._texts = {}
        self._chip_state = {}
        self._ring_key = None
        self._thumb = None
        self._thumb_key = None
        self._bar_shown = False
        self._inspector_shown = None
        self.banner = Banner(self, self.theme, 'window')
        self.banner.place_in(row=0, column=0, sticky='ew', pady=(0, px(12)), padx=(0, px(14)))
        self._build_hero()
        self._build_results()
        self._build_menu()
        self.clear_detail()
        self.flush()

    # ── 构建 ────────────────────────────────────────────────────
    def _build_hero(self):
        app, theme, px = self.app, self.theme, self.theme.px
        card = Card(self, theme, padding=(20, 18))
        card.grid(row=1, column=0, sticky='ew', padx=(0, px(14)))
        body = card.body
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        self.ring = ProgressRing(body, theme, size=84, thickness=7)
        self.ring.grid(row=0, column=0, rowspan=3, sticky='w', padx=(0, px(18)))
        self.hero_title = ttk.Label(body, style=theme.label_style('title', 'primary', 'card'))
        self.hero_title.grid(row=0, column=1, sticky='sw')
        self.hero_detail = ttk.Label(body, style=theme.label_style('secondary', 'secondary', 'card'),
                                     justify='left', wraplength=px(420))
        self.hero_detail.grid(row=1, column=1, sticky='nw', pady=(px(3), px(9)))
        chips = ttk.Frame(body, style='card.TFrame')
        chips.grid(row=2, column=1, sticky='nw')
        self.chips = {}
        for column, (key, (text, _tone)) in enumerate(STATUS.items()):
            chip = Chip(chips, theme, '%s 0' % text, 'muted')
            chip.grid(row=0, column=column, padx=(0, px(6)))
            self.chips[key] = chip
        self.clock = ttk.Label(chips, style=theme.label_style('caption', 'secondary', 'card'),
                               image=theme.icon('clock', T.TEXT_SECONDARY, 13), compound='left')
        self.clock.grid(row=0, column=len(self.chips), padx=(px(6), 0))
        actions = ttk.Frame(body, style='card.TFrame')
        actions.grid(row=0, column=2, rowspan=3, sticky='e', padx=(px(16), 0))
        self.stop_button = button(actions, theme, '停止排队', app.stop, 'danger', 'card', icon='stop', large=True)
        self.stop_button.grid(row=0, column=0, padx=(0, px(8)))
        self.start_button = button(actions, theme, '开始出图', app.start, 'primary', 'card', icon='play', large=True)
        self.start_button.grid(row=0, column=1)
        self.stop_button.state(['disabled'])
        self._actions = actions
        body.bind('<Configure>', self._fit_hero, add='+')

    def _fit_hero(self, event):
        px = self.theme.px
        wrap = max(px(220), event.width - px(84 + 18 + 16 + 8) - self._actions.winfo_reqwidth())
        if abs(wrap - self._texts.get('wrap', 0)) > 2:
            self._texts['wrap'] = wrap
            self.hero_detail.configure(wraplength=wrap)

    def _build_results(self):
        app, theme, px = self.app, self.theme, self.theme.px
        card = Card(self, theme, '出图结果', '尚未开始', 'list', 'gray', padding=(18, 14))
        card.grid(row=2, column=0, sticky='nsew', pady=(px(6), 0), padx=(0, px(14)))
        self.results_card = card
        accessory = card.accessory
        self.filter = Segmented(accessory, theme, self.view, VIEWS, 'card', command=self.refilter, min_width=72)
        self.filter.grid(row=0, column=0, padx=(0, px(12)))
        self.gallery_button = button(accessory, theme, '图库', app.open_gallery, 'secondary', 'card', icon='gallery')
        self.gallery_button.grid(row=0, column=1, padx=(0, px(6)))
        self.simple_button = button(accessory, theme, '三件套目录', app.open_simple_output, 'secondary', 'card', icon='folder')
        self.simple_button.grid(row=0, column=2, padx=(0, px(6)))
        self.folder_button = button(accessory, theme, '总目录', app.open_output, 'secondary', 'card', icon='folder')
        self.folder_button.grid(row=0, column=3)
        self.sort_button = button(accessory, theme, '排序 ▾', self._sort_menu, 'secondary', 'card')
        self.sort_button.grid(row=0, column=4, padx=(px(6), 0))

        body = card.body
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.split = tk.PanedWindow(body, orient='horizontal', background='#7B8799',
            sashwidth=px(8), sashpad=px(2), showhandle=True, handlesize=px(12),
            opaqueresize=True, borderwidth=0)
        self.split.grid(row=0, column=0, sticky='nsew')
        frame = ttk.Frame(self.split, style='card.TFrame')
        self.split.add(frame, minsize=px(360), stretch='always')
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        table = ttk.Treeview(frame, columns=[column[0] for column in COLUMNS], show=('tree', 'headings'),
                             style='Results.Treeview', selectmode='browse', height=3)
        table.heading('#0', text='状态', anchor='w', command=lambda: self.sort_by('status'))
        table.column('#0', width=px(88), minwidth=px(80), stretch=False, anchor='w')
        for key, title, width, anchor, stretch in COLUMNS:
            table.heading(key, text=title, anchor=anchor, command=lambda key=key: self.sort_by(key))
            table.column(key, width=px(width), minwidth=px(45), stretch=stretch, anchor=anchor)
        table.grid(row=0, column=0, sticky='nsew')
        table.tag_configure('alt', background=T.SURFACE_ALT)
        self.bar = ttk.Scrollbar(frame, orient='vertical', style='card.Slim.Vertical.TScrollbar', command=table.yview)
        table.configure(yscrollcommand=self._scrolled)
        self.horizontal_bar = ttk.Scrollbar(frame, orient='horizontal', style='Results.Horizontal.TScrollbar', command=table.xview)
        self.horizontal_bar.grid(row=1, column=0, sticky='ew')
        table.configure(xscrollcommand=self.horizontal_bar.set)
        table.bind('<Shift-MouseWheel>', lambda event: (table.xview_scroll(-1 if event.delta > 0 else 1, 'units'), 'break')[1])
        table.bind('<<TreeviewSelect>>', self._selected)
        table.bind('<Double-1>', self._double)
        table.bind('<Return>', lambda _e: (self.open_selected(), 'break')[1])
        table.bind('<Button-3>', self._context)
        table.bind('<Control-c>', lambda _e: (self.copy_selected(), 'break')[1])
        self.table = table
        self.empty = EmptyState(frame, theme, 'list', *EMPTY_TEXT['all'])

        self.inspector = ScrollArea(self.split, theme, 'card', gutter=8)
        self.inspector.canvas.configure(width=px(T.INSPECTOR_WIDTH))
        self._build_inspector(self.inspector.body)
        ttk.Label(body, text='拖动深色分隔条调整右侧宽度 · 拖动表头竖线调列宽 · 点击表头排序',
            style=theme.label_style('caption', 'secondary', 'card')).grid(row=1, column=0, sticky='w', pady=(px(4), 0))
        body.bind('<Configure>', self._fit_results, add='+')

    def _build_inspector(self, parent):
        theme, px = self.theme, self.theme.px
        parent.columnconfigure(0, weight=1)
        detail = ttk.Frame(parent, style='card.TFrame')
        detail.grid(row=0, column=0, sticky='nsew')
        detail.columnconfigure(0, weight=1)
        self.detail = detail
        self.preview = ttk.Label(detail, style='card.TLabel', anchor='center', cursor='hand2')
        self.preview.grid(row=0, column=0, sticky='ew', pady=(0, px(12)))
        self.preview.bind('<Button-1>', lambda _e: self.open_selected('png'))
        wrap = px(T.INSPECTOR_WIDTH - 16)
        self.detail_title = ttk.Label(detail, style=theme.label_style('headline', 'primary', 'card'),
                                      wraplength=wrap, justify='left')
        self.detail_title.grid(row=1, column=0, sticky='w')
        self.detail_sub = ttk.Label(detail, style=theme.label_style('caption', 'secondary', 'card'))
        self.detail_sub.grid(row=2, column=0, sticky='w', pady=(px(2), px(8)))
        chips = ttk.Frame(detail, style='card.TFrame')
        chips.grid(row=3, column=0, sticky='w', pady=(0, px(10)))
        self.detail_chip = Chip(chips, theme, '', 'muted')
        self.detail_chip.grid(row=0, column=0, padx=(0, px(6)))
        self.cached_chip = Chip(chips, theme, '沿用上次结果', 'muted')
        self.cached_chip.grid(row=0, column=1)
        self.facts = ttk.Frame(detail, style='card.TFrame')
        self.facts.grid(row=4, column=0, sticky='ew')
        self.facts.columnconfigure(1, weight=1)
        self.notes = ttk.Frame(detail, style='card.TFrame')
        self.notes.grid(row=5, column=0, sticky='ew', pady=(px(10), 0))
        self.notes.columnconfigure(0, weight=1)
        actions = ttk.Frame(detail, style='card.TFrame')
        actions.grid(row=6, column=0, sticky='w', pady=(px(8), 0))
        self.open_buttons = {}
        for index, (kind, text, icon) in enumerate((('png', '打开预览图', 'gallery'), ('dwg', '打开 DWG', 'doc'),
                                                     ('xlsx', '打开界址点成果表', 'list'),
                                                     ('docx', '打开地籍调查表', 'doc'),
                                                     ('csv', '打开界址点 CSV', 'list'), ('log','打开日志','doc'))):
            widget = button(actions, theme, text, lambda kind=kind: self.open_selected(kind), 'plain', 'card', icon=icon)
            widget.grid(row=index, column=0, sticky='w')
            self.open_buttons[kind] = widget
        self.detail_empty = EmptyState(parent, theme, 'info', '未选择宗地', '选择左侧的一行，查看预览图与检查结果。')
        self.detail_empty.message.configure(wraplength=px(T.INSPECTOR_WIDTH - 40))
        self.detail_empty.grid(row=1, column=0, sticky='ew', pady=(px(48), 0))

    def _build_menu(self):
        menu = tk.Menu(self, tearoff=False)
        menu.add_command(label='打开预览图', command=lambda: self.open_selected('png'))
        menu.add_command(label='打开 DWG', command=lambda: self.open_selected('dwg'))
        menu.add_command(label='打开界址点成果表', command=lambda: self.open_selected('xlsx'))
        menu.add_command(label='打开地籍调查表', command=lambda: self.open_selected('docx'))
        menu.add_command(label='打开界址点 CSV', command=lambda: self.open_selected('csv'))
        menu.add_command(label='打开日志', command=lambda: self.open_selected('log'))
        menu.add_separator()
        menu.add_command(label='复制宗地代码', command=self.copy_selected)
        menu.add_command(label='复制文件名', command=lambda: self.copy_selected('stem'))
        self.menu = menu

    # ── 布局响应 ────────────────────────────────────────────────
    def _scrolled(self, first, last):
        self.bar.set(first, last)
        needed = float(first) > 0.0 or float(last) < 1.0
        if needed != self._bar_shown:
            self._bar_shown = needed
            if needed:
                self.bar.grid(row=0, column=1, sticky='ns')
            else:
                self.bar.grid_remove()

    def _fit_results(self, event):
        show = event.width >= self.theme.px(INSPECTOR_MIN_BODY)
        if show == self._inspector_shown:
            return
        self._inspector_shown = show
        if show:
            self.split.add(self.inspector, minsize=self.theme.px(270), width=self.theme.px(310), stretch='never')
        else:
            if str(self.inspector) in map(str, self.split.panes()):self.split.forget(self.inspector)

    def _sort_menu(self):
        menu = tk.Menu(self, tearoff=False)
        for key, title in (('number', '原始序号'), ('status', '状态'), ('parcel', '宗地代码'),
                           ('fid', '源 FID'), ('j', '缺 J 数'), ('owners', '缺临边名称数'), ('seconds', '耗时')):
            menu.add_command(label=title, command=lambda key=key: self.sort_by(key))
        menu.tk_popup(self.sort_button.winfo_rootx(), self.sort_button.winfo_rooty()+self.sort_button.winfo_height())

    def _order(self, number):
        row=self.raw[number]
        value={'number':number, 'status':{'failed':0,'review':1,'cancelled':2,'ok':3}.get(row.get('status'),4),
            'parcel':row.get('parcel_id',''), 'fid':row.get('oid',-1), 'seconds':row.get('seconds',0),
            'j':(row.get('J_expected') or 0)-(row.get('J_placed') or 0),
            'owners':(row.get('owner_expected') or 0)-(row.get('owner_covered') or 0)}[self.sort_key]
        return value,number

    def sort_by(self, key):
        self.sort_reverse=not self.sort_reverse if self.sort_key==key else key in ('seconds','j','owners')
        self.sort_key=key
        self.refilter()

    def check_targets(self):
        return [self.start_button, self.stop_button, self.table]

    # ── 文本小工具 ──────────────────────────────────────────────
    def _set(self, widget, text):
        key = str(widget)
        if self._texts.get(key) != text:
            self._texts[key] = text
            widget.configure(text=text)

    def _hero(self, title, detail):
        self._set(self.hero_title, title)
        self._set(self.hero_detail, detail)

    def _ring(self, key, fraction, color, value='', caption='', glyph=None):
        if key != self._ring_key or self.ring.spinning:
            self._ring_key = key
            self.ring.show(fraction, color, value, caption, glyph)

    def _counts(self, counts):
        for key, chip in self.chips.items():
            text, tone = STATUS[key]
            count = int(counts.get(key, 0))
            state = ('%s %d' % (text, count), tone if count else 'muted')
            if self._chip_state.get(key) != state:
                self._chip_state[key] = state
                chip.set(*state)
            if key == 'cancelled':
                if count:
                    chip.grid()
                else:
                    chip.grid_remove()

    def set_buttons(self, running, stopping=False):
        self.start_button.state(['disabled'] if running else ['!disabled'])
        self.stop_button.state(['!disabled'] if running and not stopping else ['disabled'])

    # ── 状态（由 app 调用） ─────────────────────────────────────
    def refresh_idle(self, issues, form):
        """未出图时，总览显示还缺哪些设置，或本次将出图的范围。"""
        if self.state_name != 'idle':
            return
        if issues:
            messages = [text.rstrip('。') for text in dict.fromkeys(issue.message for issue in issues)]
            more = ' 等' if len(messages) > 3 else ''
            self._ring(('idle', 'issues'), 0, T.WARNING, glyph=('alert', T.WARNING))
            self._hero('还差 %d 项设置' % len(messages),
                       '；'.join(messages[:3]) + more + '。点“开始出图”会定位到第一项。')
        else:
            _tone, scope = fid_summary(form.oids, self.app.record_count())
            parts = [scope.rstrip('。'), '%s 个进程' % str(form.workers).strip(),
                     'PNG 预览 %s DPI' % str(form.dpi).strip() if form.previews else '不生成 PNG 预览']
            self._ring(('idle', 'ready'), 0, T.ACCENT, glyph=('play', T.ACCENT))
            self._hero('准备就绪', ' · '.join(parts))
        self._counts({})
        self._set(self.clock, '')
        self.set_buttons(False)

    def begin(self):
        """开始新一轮：清空结果，圆环转为等待动画。"""
        self.state_name = 'preparing'
        self.rows.clear()
        self.raw.clear()
        self.shown = []
        self.table.delete(*self.table.get_children())
        self.view.set('all')
        self.clear_detail()
        self._ring_key = None
        self.ring.spin('准备中')
        self._hero('正在准备', '正在读取图层并建立邻宗空间索引…')
        self._counts({})
        self._set(self.clock, '已用 0:00')
        self.banner.hide()
        self.set_buttons(True)
        self._set(self.results_card.caption_label, '正在准备…')
        self.flush()

    def tick(self, stats, elapsed, stopping=False):
        """出图中每 100 毫秒调用一次。"""
        self._set(self.clock, '已用 %s' % clock_text(elapsed))
        self.set_buttons(True, stopping)
        if stats.total is None:
            if stopping:
                self._hero('正在停止', '已停止排队，正在等待当前任务结束…')
            return
        self.state_name = 'running'
        percent = int(stats.fraction * 100)
        self._ring(('run', stats.done, stats.total, stopping), stats.fraction, T.MUTED if stopping else T.ACCENT,
                   '%d%%' % percent, '%d/%d' % (stats.done, stats.total))
        if stopping:
            self._hero('正在停止', '已停止继续排队，正在进行的宗地完成后结束。')
        else:
            remaining = stats.remaining()
            eta = '预计还需 %s' % format_duration(remaining) if remaining else '正在估算剩余时间'
            self._hero('正在出图', '已完成 %d / %d 宗 · %s' % (stats.done, stats.total, eta))
        self._counts(stats.counts)
        self._set(self.results_card.caption_label, '已完成 %d / %d 宗' % (stats.done, stats.total))

    def finish(self, result, stats):
        """引擎返回后：总览显示结论，必要时提示源数据变化或无效几何。"""
        self.state_name = 'done'
        for item in result.get('results') or []:
            if int(item.get('number', 0)) not in self.rows:
                self.add_result(item)
        summary = result.get('summary') or {}
        requested, generated = int(summary.get('requested', 0)), int(summary.get('generated', 0))
        review, failed = int(summary.get('review', 0)), int(summary.get('failed', 0))
        cancelled = int(summary.get('cancelled', 0))
        delivery = summary.get('delivery_audit') or summary.get('simple_export') or {}
        delivery_failed = bool(delivery and delivery.get('passed') is False)
        if cancelled:
            color, glyph, title = T.MUTED, 'stop', '已停止'
        elif failed:
            color, glyph, title = T.DANGER, 'alert', '出图完成，%d 宗失败' % failed
        elif delivery_failed:
            color, glyph, title = T.DANGER, 'alert', '交付校验未通过'
        elif review:
            color, glyph, title = T.WARNING, 'alert', '出图完成，%d 宗需复核' % review
        else:
            color, glyph, title = T.SUCCESS, 'check', '出图完成'
        fraction = (requested - cancelled) / requested if requested and cancelled else 1.0
        self._ring(('done', title), fraction, color, glyph=(glyph, color))
        parts = ['已生成 %d / %d 宗' % (generated, requested)]
        parts += ['需复核 %d' % review] if review else []
        parts += ['失败 %d' % failed] if failed else []
        parts += ['已停止 %d' % cancelled] if cancelled else []
        extra_msg = ''
        if delivery:
            iso = int(delivery.get('isolated_manual') or 0)
            extra_msg = ' · DWG 版本 %s' % delivery.get('dwg_version', 'AC1018')
            if iso:
                extra_msg += '（已隔离 %d 宗待人工修改）' % iso
        self._hero(title, '，'.join(parts) + '。总耗时 %s，%d 个进程%s。' % (
            format_duration(summary.get('seconds')), int(summary.get('workers') or 0), extra_msg))
        self._counts(stats.counts)
        self._set(self.clock, '用时 %s' % clock_text(summary.get('seconds')))
        self.set_buttons(False)
        self._set(self.results_card.caption_label, '保存在 %s' % Path(result.get('output', '')).name)
        changed = summary.get('changed_source_files') or []
        invalid = summary.get('invalid_source_rows') or []
        if delivery_failed:
            reasons = []
            if delivery.get('duplicate_conflicts'):
                reasons.append('重复宗地号 %d 宗未覆盖' % len(delivery['duplicate_conflicts']))
            if delivery.get('dwg_failed'):
                reasons.append('DWG 转换失败 %d 宗' % len(delivery['dwg_failed']))
            if delivery.get('missing_files'):
                reasons.append('缺件 %d 宗' % len(delivery['missing_files']))
            if delivery.get('remaining_dxf_count'):
                reasons.append('残留 DXF %d 个' % int(delivery['remaining_dxf_count']))
            self.banner.show('warn', '交付校验未通过，请勿直接对外提交',
                             '；'.join(reasons) or '请核查简易版目录与批次摘要。')
        elif changed:
            names = '、'.join(Path(path).name for path in changed)
            self.banner.show('warn', '源数据在出图期间被修改',
                             '%s 在出图过程中发生了变化，本次成果可能不一致，建议重新出图。' % names)
        elif invalid:
            self.banner.show('accent', '图层中有 %d 条无效几何未出图' % len(invalid),
                             '已记录在成果文件夹的“批次摘要.json”中，不会自动修复。')
        else:
            self.banner.hide()
        self.flush()
        if self.selected is not None:
            self.show_detail(self.selected)

    def show_error(self, message):
        self.state_name = 'error'
        self._ring(('error', message), 0, T.DANGER, glyph=('xmark', T.DANGER))
        self._hero('生成中止', message)
        self.set_buttons(False)
        self._set(self.results_card.caption_label, '本次未完成')
        self.flush()

    # ── 结果表 ──────────────────────────────────────────────────
    def add_result(self, result):
        row = ResultRow.from_result(result)
        self.raw[row.number] = result
        self.rows[row.number] = row
        if row.matches(self.view.get()):
            self._insert(row)
        if self.selected == row.number:
            self.show_detail(row.number)

    @staticmethod
    def _values(row):
        generated = row.generated
        return (row.parcel_id or '—', '' if row.oid is None else row.oid, row.j_text if generated else '—',
                row.owners_text if generated else '—', row.seconds_text)

    def _insert(self, row):
        iid = str(row.number)
        image = self.theme.status_dots[row.tone]
        if self.table.exists(iid):
            self.table.item(iid, text=row.status_text, image=image, values=self._values(row))
            return
        follow = self.table.yview()[1] >= 0.999
        ordered=sorted(self.shown+[row.number], key=self._order, reverse=self.sort_reverse)
        index=ordered.index(row.number)
        self.shown.insert(index, row.number)
        self.table.insert('', index, iid=iid, text=row.status_text, image=image, values=self._values(row))
        for position in range(index, len(self.shown)):  # 结果基本按序到达，通常只改最后一行
            self.table.item(str(self.shown[position]), tags=('alt',) if position % 2 else ())
        if follow and index == len(self.shown) - 1 and self.state_name in ('preparing', 'running'):
            self.table.see(iid)

    def refilter(self):
        view = self.view.get()
        self.table.delete(*self.table.get_children())
        self.shown = sorted((number for number, row in self.rows.items() if row.matches(view)),
                            key=self._order, reverse=self.sort_reverse)
        for position, number in enumerate(self.shown):
            row = self.rows[number]
            self.table.insert('', 'end', iid=str(number), text=row.status_text, image=self.theme.status_dots[row.tone],
                              values=self._values(row), tags=('alt',) if position % 2 else ())
        if self.selected in self.shown:
            self.table.selection_set(str(self.selected))
            self.table.see(str(self.selected))
        self.flush()

    def flush(self):
        """每批事件处理完后更新筛选计数与空状态。"""
        rows = self.rows.values()
        counts = {'all': len(self.rows), 'review': sum(row.status == 'review' for row in rows),
                  'failed': sum(row.status in ('failed', 'cancelled') for row in rows)}
        self.filter.set_options([(key, '%s %d' % (text, counts[key]) if counts['all'] else text)
                                 for key, text in VIEWS])
        if self.shown:
            self.empty.place_forget()
            return
        view = self.view.get()
        if view == 'all' and self.state_name in ('preparing', 'running'):
            view = 'running'
        title, message = EMPTY_TEXT[view]
        self._set(self.empty.title, title)
        self._set(self.empty.message, message)
        self.empty.place(relx=.5, rely=.52, anchor='center')

    # ── 详情 ────────────────────────────────────────────────────
    def _files(self, row):
        folder = self.app.result_folder()
        return row.files(folder) if folder is not None and row.stem else None

    def _selected(self, _event=None):
        selection = self.table.selection()
        if selection:
            self.show_detail(int(selection[0]))
        else:
            self.clear_detail()

    def clear_detail(self):
        self.selected = None
        self.detail.grid_remove()
        self.detail_empty.grid()

    def show_detail(self, number):
        row = self.rows.get(number)
        if row is None:
            self.clear_detail()
            return
        theme, px = self.theme, self.theme.px
        self.selected = number
        self.detail_empty.grid_remove()
        self.detail.grid()
        files = self._files(row)
        png = files['png'] if files and files['png'].is_file() else None
        self._show_thumbnail(png)
        self.detail_title.configure(text=row.parcel_id or '（无宗地代码）')
        self.detail_sub.configure(text='序号 %03d · 源 FID %s' % (row.number, row.oid))
        self.detail_chip.set(row.status_text, row.tone)
        if row.cached:
            self.cached_chip.grid()
        else:
            self.cached_chip.grid_remove()
        for child in self.facts.winfo_children():
            child.destroy()
        for index, (name, value) in enumerate(self._facts(row)):
            ttk.Label(self.facts, text=name, style=theme.label_style('secondary', 'secondary', 'card')).grid(
                row=index, column=0, sticky='w', pady=px(2))
            ttk.Label(self.facts, text=value, style=theme.label_style('body', 'primary', 'card')).grid(
                row=index, column=1, sticky='e', pady=px(2))
        for child in self.notes.winfo_children():
            child.destroy()
        notes = row.notes()
        tone = {'failed': 'bad', 'cancelled': 'muted'}.get(row.status, 'warn')
        if row.status == 'ok':
            notes, tone = ['J 与临边名称已全部放下。'], 'ok'
        for index, note in enumerate(notes):
            line = StatusLine(self.notes, theme, 'card', wrap=T.INSPECTOR_WIDTH - 30)
            line.set(tone, note)
            line.grid(row=index, column=0, sticky='ew', pady=(0, px(4)))
        for kind, widget in self.open_buttons.items():
            if kind == 'dwg':
                exists = bool(files) and (files['dwg'].is_file() or files['dxf'].is_file())
            else:
                exists = bool(files) and files[kind].is_file()
            widget.state(['!disabled'] if exists else ['disabled'])
        self.inspector.canvas.yview_moveto(0)

    def _show_thumbnail(self, png):
        if png is None:
            self.preview.grid_remove()
            return
        try:
            key = (str(png), png.stat().st_mtime)
        except OSError:
            self.preview.grid_remove()
            return
        if key != self._thumb_key:
            image = self.theme.painter.thumbnail(png, *THUMB_SIZE)
            self._thumb = tk.PhotoImage(master=self, data=png_data(image)) if image is not None else None
            self._thumb_key = key
        if self._thumb is None:
            self.preview.grid_remove()
        else:
            self.preview.configure(image=self._thumb)
            self.preview.grid()

    def _facts(self, row):
        if not row.generated:
            return [('耗时', row.seconds_text)]

        def value(number, unit=''):
            return '—' if number is None else '%s%s' % (number, unit)
        facts = [('比例尺', '1:%d' % row.scale if row.scale else '—'),
                 ('J 已放 / 候选', row.j_text.replace('/', ' / ')),
                 ('三交必设 J', value(row.mandatory_j)),
                 ('分界线', value(row.dividers, ' 条')),
                 ('临边已放 / 应放', row.owners_text.replace('/', ' / ')),
                 ('点圈相交', value(row.circle_overlaps, ' 对')),
                 ('引线交红线', value(row.red_crossings, ' 次'))]
        neighbors = self.raw.get(row.number, {}).get('neighbor_count')
        if neighbors is not None:
            facts.append(('相邻宗地', '%s 宗' % neighbors))
        facts.append(('耗时', row.seconds_text))
        return facts

    # ── 操作 ────────────────────────────────────────────────────
    def open_selected(self, kind=None):
        row = self.rows.get(self.selected)
        files = self._files(row) if row else None
        if not files:
            return False
        if kind is None:
            kind = 'png' if files['png'].is_file() else ('dwg' if files['dwg'].is_file() else 'dxf')
        if kind == 'dwg' and not files['dwg'].is_file() and files['dxf'].is_file():
            kind = 'dxf'
        if not files[kind].is_file():
            self.app.toast.show('文件不存在：%s' % files[kind].name, 'muted', 'info')
            return False
        return self.app.open_path(files[kind])

    def copy_selected(self, what='parcel'):
        row = self.rows.get(self.selected)
        if row is None:
            return
        text = row.stem if what == 'stem' else row.parcel_id
        self.clipboard_clear()
        self.clipboard_append(text)
        self.app.toast.show('已复制 %s' % text, 'accent', 'check')

    def _double(self, event):
        if self.table.identify_region(event.x, event.y) in ('cell', 'tree'):
            self.open_selected()
            return 'break'
        return None

    def _context(self, event):
        iid = self.table.identify_row(event.y)
        if not iid:
            return
        self.table.selection_set(iid)
        self.table.focus(iid)
        self.show_detail(int(iid))
        files = self._files(self.rows[int(iid)])
        for index, kind in enumerate(('png', 'dwg', 'xlsx', 'docx', 'csv')):
            ok = bool(files) and (files['dwg'].is_file() or files['dxf'].is_file() if kind == 'dwg' else files[kind].is_file())
            self.menu.entryconfigure(index, state='normal' if ok else 'disabled')
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()
