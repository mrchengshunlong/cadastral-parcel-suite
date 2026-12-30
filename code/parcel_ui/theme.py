"""ttk 主题：以 clam 为底，用超采样位图元素重建按钮、输入框、开关、分段控件、表格和滚动条。

样式命名统一为 “表面.类别.ttk类”，例如 card.primary.TButton、window.Field.TEntry。
表面（surface）决定控件四角透明处露出的底色，必须与所在容器一致。
"""
import itertools
import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from . import tokens as T
from .assets import Painter, mix, png_data

# 控件可能放置的底色
SURFACES = {
    'window': T.WINDOW,
    'card': T.SURFACE,
    'side': T.SIDEBAR,
    'accent': T.ACCENT_TINT,
    'ok': T.SUCCESS_TINT,
    'warn': T.WARNING_TINT,
    'bad': T.DANGER_TINT,
    'muted': T.MUTED_TINT,
}

TEXT_COLORS = {
    'primary': T.TEXT,
    'secondary': T.TEXT_SECONDARY,
    'tertiary': T.TEXT_TERTIARY,
    'accent': T.ACCENT,
    'ok': T.SUCCESS,
    'warn': T.WARNING,
    'bad': T.DANGER,
    'muted': T.MUTED,
    'white': '#FFFFFF',
}

# 按钮：各状态 (填充, 描边)，以及文字色
_PUSH_BORDER = ('#000000', .14)
BUTTON_KINDS = {
    'primary': {
        'normal': (T.ACCENT, None), 'hover': (T.ACCENT_HOVER, None), 'pressed': (T.ACCENT_PRESSED, None),
        'disabled': (T.ACCENT_DISABLED, None), 'text': '#FFFFFF', 'disabled_text': '#FFFFFF',
        'shadow': (.6, 1.2, .10)},
    'secondary': {
        'normal': ('#FFFFFF', _PUSH_BORDER), 'hover': ('#FAFAFC', ('#000000', .18)),
        'pressed': ('#E9E9EE', ('#000000', .18)), 'disabled': (('#FFFFFF', .7), ('#000000', .07)),
        'text': T.TEXT, 'disabled_text': T.TEXT_TERTIARY, 'shadow': (.5, 1, .05)},
    'danger': {
        'normal': ('#FFFFFF', _PUSH_BORDER), 'hover': ('#FFF8F8', ('#000000', .18)),
        'pressed': ('#FBE9EB', ('#000000', .18)), 'disabled': (('#FFFFFF', .7), ('#000000', .07)),
        'text': T.DANGER, 'disabled_text': T.TEXT_TERTIARY, 'shadow': (.5, 1, .05)},
    'plain': {
        'normal': (None, None), 'hover': ((T.ACCENT, .08), None), 'pressed': ((T.ACCENT, .15), None),
        'disabled': (None, None), 'text': T.ACCENT, 'disabled_text': T.ACCENT_DISABLED, 'shadow': None},
    'quiet': {
        'normal': (None, None), 'hover': (('#000000', .055), None), 'pressed': (('#000000', .10), None),
        'disabled': (None, None), 'text': T.TEXT_SECONDARY, 'disabled_text': T.TEXT_TERTIARY, 'shadow': None},
}

GROW = (240, 0)  # 可拉伸元素的中心默认放大到约这么宽/高（像素）；大面积元素单独指定


def _border_box(border):
    """ttk 的 -border 写法（1～4 个数）→ (左, 上, 右, 下)。"""
    values = list(border) if isinstance(border, (tuple, list)) else [border]
    values = [int(value) for value in values]
    if len(values) == 1:
        values *= 4
    elif len(values) == 2:
        values += values
    elif len(values) == 3:
        values.append(values[1])
    return tuple(values[:4])


_THEME_IDS = itertools.count(1)


def enable_hidpi():
    """Windows：创建 Tk 之前声明系统 DPI 感知，避免 125%/150% 缩放下界面被位图拉伸而发虚。"""
    if sys.platform != 'win32':
        return False
    try:
        import ctypes
        try:
            return ctypes.windll.shcore.SetProcessDpiAwareness(1) == 0
        except (AttributeError, OSError):
            return bool(ctypes.windll.user32.SetProcessDPIAware())
    except Exception:
        return False


class Theme:
    """一个 Tk 解释器内的全部样式、字体与位图。"""

    def __init__(self, root):
        self.root = root
        self.scale = max(1.0, round(root.winfo_fpixels('1i') / 96.0, 2))
        self.painter = Painter(self.scale)
        self.px = self.painter.px
        self._photos = {}
        self._label_styles = set()
        self.style = ttk.Style(root)
        self._init_fonts()
        self.name = 'parcel_light_%d' % next(_THEME_IDS)
        self.style.theme_create(self.name, parent='clam')
        self.style.theme_use(self.name)
        self._base()
        self._buttons()
        self._fields()
        self._toggles()
        self._containers()
        self._chips()
        self._table()
        self._scrollbars()
        self._option_database()

    # ── 资源 ────────────────────────────────────────────────────
    def photo(self, key, factory):
        """按 key 缓存 tk.PhotoImage；factory 返回 PIL 图像。"""
        image = self._photos.get(key)
        if image is None:
            image = tk.PhotoImage(master=self.root, data=png_data(factory()))
            self._photos[key] = image
        return image

    def icon(self, name, color=T.TEXT, size=16, opacity=1.0, stroke=1.75):
        color = TEXT_COLORS.get(color, color)
        return self.photo(('icon', name, color, size, opacity, stroke),
                          lambda: self.painter.icon(name, color, size, stroke=stroke, opacity=opacity))

    def tile(self, name, color='blue', size=28):
        color = T.TILES.get(color, color)
        return self.photo(('tile', name, color, size), lambda: self.painter.tile(name, color, size, glyph=size * .6))

    def font(self, role):
        return self.fonts[role]

    def linespace(self, role='body'):
        return self.fonts[role].metrics('linespace')

    def surface(self, name):
        return SURFACES[name]

    def label_style(self, role='body', color='primary', surface='card'):
        """按需生成文字样式：surface.role.color.TLabel。"""
        name = '%s.%s.%s.TLabel' % (surface, role, color)
        if name not in self._label_styles:
            self.style.configure(name, background=SURFACES[surface], foreground=TEXT_COLORS.get(color, color),
                                 font=self.fonts[role])
            self.style.map(name, foreground=[('disabled', T.TEXT_TERTIARY)])
            self._label_styles.add(name)
        return name

    # ── 字体 ────────────────────────────────────────────────────
    def _init_fonts(self):
        available = set(tkfont.families(self.root))
        default = tkfont.nametofont('TkDefaultFont', root=self.root).actual('family')
        ui = next((name for name in T.UI_FAMILIES if name in available), default)
        number = next((name for name in T.NUMBER_FAMILIES if name in available), ui)
        self.family, self.number_family = ui, number
        self.fonts = {}
        for role, (size, weight, group) in T.TYPE.items():
            self.fonts[role] = tkfont.Font(self.root, family=number if group == 'number' else ui,
                                           size=size, weight=weight)
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont', 'TkTooltipFont',
                     'TkCaptionFont', 'TkSmallCaptionFont', 'TkIconFont'):
            try:
                tkfont.nametofont(name, root=self.root).configure(family=ui, size=T.TYPE['body'][0])
            except tk.TclError:
                pass

    # ── 通用 ────────────────────────────────────────────────────
    def _fixed_background(self, name, color):
        """锁定背景色，避免继承父样式在悬停/按下时换底色（会露出方角）。"""
        self.style.map(name, background=[('disabled', color), ('!disabled', color)])

    def _element(self, name, images, border, padding=0, sticky='nsew', grow=GROW):
        """images: [(状态..., 图像)]，最后一项为默认图像（无状态）。

        可拉伸的元素先放大九宫格中心再注册，并把元素的自然尺寸固定为原图尺寸（布局不变）。"""
        *stated, default = images
        size = {}
        if sticky == 'nsew':
            edges = _border_box(border)
            size = {'width': default.width(), 'height': default.height()}
            default = self._grown(default, edges, grow)
            stated = [(state, self._grown(image, edges, grow)) for state, image in stated]
        specs = [tuple(state.split()) + (image,) for state, image in stated]
        self.style.element_create(name, 'image', default, *specs, border=border, padding=padding, sticky=sticky,
                                  **size)

    def _grown(self, image, edges, grow=GROW):
        """把九宫格图像的中间一行/一列复制到约 grow 像素宽（高），像素与 ttk 平铺的结果一致。

        ttk 按原图中心逐块平铺；中心只有几像素时，一张大卡片每次重绘要贴上万块。带半透明边缘的
        图像在 X11 上每块都要回读背景，界面首次显示会卡十几秒。中心放大后每个控件只需贴几块。"""
        key = ('grown', str(image), edges, grow)
        cached = self._photos.get(key)
        if cached is not None:
            return cached
        left, top, right, bottom = edges
        width, height = image.width(), image.height()
        center_w, center_h = width - left - right, height - top - bottom
        grow_x = -(-self.px(grow[0]) // center_w) * center_w if grow[0] and (left or right) and center_w > 0 else 0
        grow_y = -(-self.px(grow[1]) // center_h) * center_h if grow[1] and (top or bottom) and center_h > 0 else 0
        if not grow_x and not grow_y:
            return image
        grown = tk.PhotoImage(master=self.root, width=width + grow_x, height=height + grow_y)
        columns = [(0, left, 0, left), (left, width - right, left, width - right + grow_x),
                   (width - right, width, width - right + grow_x, width + grow_x)]
        rows = [(0, top, 0, top), (top, height - bottom, top, height - bottom + grow_y),
                (height - bottom, height, height - bottom + grow_y, height + grow_y)]
        for x1, x2, to_x1, to_x2 in columns:
            for y1, y2, to_y1, to_y2 in rows:
                if x2 > x1 and y2 > y1:  # -to 区域大于 -from 时 Tk 会平铺复制
                    self.root.tk.call(grown, 'copy', image, '-from', x1, y1, x2, y2,
                                      '-to', to_x1, to_y1, to_x2, to_y2, '-compositingrule', 'set')
        self._photos[key] = grown
        return grown

    def _base(self):
        style = self.style
        style.configure('.', background=T.WINDOW, foreground=T.TEXT, font=self.fonts['body'],
                        borderwidth=0, relief='flat', focuscolor=T.ACCENT, focusthickness=0,
                        selectbackground=T.TEXT_SELECTED, selectforeground=T.TEXT, insertcolor=T.TEXT,
                        insertwidth=max(1, self.px(1)), fieldbackground=T.SURFACE, troughcolor=T.WINDOW,
                        bordercolor=T.BORDER, lightcolor=T.SURFACE, darkcolor=T.BORDER)
        style.map('.', foreground=[('disabled', T.TEXT_TERTIARY)])
        for surface, color in SURFACES.items():
            style.configure('%s.TFrame' % surface, background=color)
            style.configure('%s.TLabel' % surface, background=color)

    # ── 按钮 ────────────────────────────────────────────────────
    def _button_faces(self, kind, height, radius, margin):
        spec = BUTTON_KINDS[kind]
        width = 2 * radius + 6
        painter = self.painter

        def face(state, ring=False):
            fill, border = spec[state]
            shadow = spec['shadow'] if state not in ('disabled', 'pressed') and fill is not None else None
            return lambda: painter.panel(width, height, radius, fill, border=border, margin=margin, shadow=shadow,
                                         ring=(T.ACCENT, .42) if ring else None,
                                         ring_width=T.FOCUS_RING if ring else 0)
        key = ('button', kind, height, radius, margin)
        images = [
            ('disabled', self.photo(key + ('disabled',), face('disabled'))),
            ('pressed', self.photo(key + ('pressed',), face('pressed'))),
            ('user1 active', self.photo(key + ('hover-ring',), face('hover', True))),
            ('user1', self.photo(key + ('ring',), face('normal', True))),
            ('active', self.photo(key + ('hover',), face('hover'))),
            self.photo(key + ('normal',), face('normal')),
        ]
        border = self.px(radius) + self.px(margin) + 1
        return images, border, self.px(margin)

    def _buttons(self):
        style = self.style
        sizes = {
            '': (T.BUTTON_HEIGHT, T.CONTROL_RADIUS, T.FOCUS_MARGIN, 'body', 14),
            'Large': (T.LARGE_BUTTON_HEIGHT, 10, T.FOCUS_MARGIN, 'headline', 20),
            'Inline': (24, 6, 0, 'body', 6),  # 嵌在输入框内（步进器 ±），不取焦点
        }
        for kind in BUTTON_KINDS:
            for size, (height, radius, margin, role, pad_x) in sizes.items():
                if size == 'Inline' and kind not in ('quiet', 'plain'):
                    continue
                element = 'Btn.%s%s.face' % (kind, size)
                images, border, padding = self._button_faces(kind, height, radius, margin)
                self._element(element, images, border, padding)
                spec = BUTTON_KINDS[kind]
                for surface, color in SURFACES.items():
                    name = '%s.%s%s.TButton' % (surface, kind, size)
                    style.layout(name, [('Button.background', {'sticky': 'nsew', 'children': [
                        (element, {'sticky': 'nsew', 'children': [
                            ('Button.padding', {'sticky': 'nsew', 'children': [
                                ('Button.label', {'sticky': 'nsew'})]})]})]})])
                    style.configure(name, background=color, foreground=spec['text'], font=self.fonts[role],
                                    padding=(self.px(pad_x), 0), anchor='center', space=self.px(6), width=0)
                    style.map(name, foreground=[('disabled', spec['disabled_text']), ('!disabled', spec['text'])])
                    self._fixed_background(name, color)

    # ── 输入框、下拉框 ──────────────────────────────────────────
    def _fields(self):
        style, painter, px = self.style, self.painter, self.px
        radius, margin, height = 7, T.FOCUS_MARGIN, T.CONTROL_HEIGHT
        width = 2 * (radius + margin) + 6

        def face(fill, border, ring=None):
            return lambda: painter.panel(width, height, radius, fill, border=border, margin=margin,
                                         ring=ring, ring_width=T.FOCUS_RING if ring else 0)
        key = ('field',)
        images = [
            ('disabled', self.photo(key + ('disabled',), face('#F5F5F7', '#E3E3E8'))),
            ('invalid focus', self.photo(key + ('invalid-focus',), face('#FFFFFF', T.DANGER, (T.DANGER, .22)))),
            ('invalid', self.photo(key + ('invalid',), face('#FFFFFF', T.DANGER))),
            ('focus', self.photo(key + ('focus',), face('#FFFFFF', T.ACCENT, (T.ACCENT, .32)))),
            ('pressed', self.photo(key + ('focus',), face('#FFFFFF', T.ACCENT, (T.ACCENT, .32)))),
            self.photo(key + ('normal',), face('#FFFFFF', T.BORDER)),
        ]
        border = px(radius) + px(margin) + 1
        inner = px(margin) + max(1, px(1))
        self._element('Field.face', images, border, inner, grow=(900, 16))
        self.field_inner = inner

        line = self.linespace('body')
        pad_y = max(0, (px(height) - 2 * max(1, px(1)) - line) // 2)
        chevron = lambda color: (lambda: self._spaced_icon('updown', color, 14, right=9))
        self._element('Combo.chevron', [
            ('disabled', self.photo(('chevron', 'disabled'), chevron(T.TEXT_TERTIARY))),
            self.photo(('chevron', 'normal'), chevron(T.TEXT_SECONDARY)),
        ], 0, 0, sticky='')
        for surface, color in SURFACES.items():
            entry = '%s.Field.TEntry' % surface
            style.layout(entry, [('Entry.background', {'sticky': 'nsew', 'children': [
                ('Field.face', {'sticky': 'nsew', 'children': [
                    ('Entry.padding', {'sticky': 'nsew', 'children': [
                        ('Entry.textarea', {'sticky': 'nsew'})]})]})]})])
            style.configure(entry, background=color, foreground=T.TEXT, fieldbackground='#FFFFFF',
                            padding=(px(9), pad_y))
            style.map(entry, foreground=[('disabled', T.TEXT_TERTIARY)])
            self._fixed_background(entry, color)

            combo = '%s.Field.TCombobox' % surface
            style.layout(combo, [('Combobox.background', {'sticky': 'nsew', 'children': [
                ('Field.face', {'sticky': 'nsew', 'children': [
                    ('Combo.chevron', {'side': 'right', 'sticky': ''}),
                    ('Combobox.padding', {'expand': '1', 'sticky': 'nsew', 'children': [
                        ('Combobox.textarea', {'sticky': 'nsew'})]})]})]})])
            style.configure(combo, background=color, foreground=T.TEXT, fieldbackground='#FFFFFF',
                            padding=(px(9), pad_y, px(2), pad_y), arrowsize=px(12))
            for name, fg in ((combo, T.TEXT), ('%s.FieldEmpty.TCombobox' % surface, T.TEXT_TERTIARY)):
                if name != combo:
                    style.layout(name, style.layout(combo))
                    style.configure(name, background=color, foreground=fg, fieldbackground='#FFFFFF',
                                    padding=(px(9), pad_y, px(2), pad_y))
                style.map(name, foreground=[('disabled', T.TEXT_TERTIARY), ('!disabled', fg)],
                          selectbackground=[('!disabled', '#FFFFFF')], selectforeground=[('!disabled', fg)],
                          fieldbackground=[('!disabled', '#FFFFFF')])
                self._fixed_background(name, color)

            # 组合控件的外框（步进器、带占位符的路径框）
            box = '%s.FieldBox.TFrame' % surface
            style.layout(box, [('Frame.background', {'sticky': 'nsew', 'children': [
                ('Field.face', {'sticky': 'nsew'})]})])
            style.configure(box, background=color, padding=inner)
            self._fixed_background(box, color)

        bare = 'Bare.TEntry'  # 放在 FieldBox 内、无边框
        style.layout(bare, [('Entry.background', {'sticky': 'nsew', 'children': [
            ('Entry.padding', {'sticky': 'nsew', 'children': [('Entry.textarea', {'sticky': 'nsew'})]})]})])
        style.configure(bare, background='#FFFFFF', foreground=T.TEXT, padding=(px(2), max(0, pad_y - 1)))
        style.map(bare, background=[('disabled', '#F5F5F7'), ('!disabled', '#FFFFFF')],
                  foreground=[('disabled', T.TEXT_TERTIARY)])

    def _spaced_icon(self, name, color, size, right=0, left=0):
        from PIL import Image
        mark = self.painter.icon(name, color, size)
        image = Image.new('RGBA', (mark.width + self.px(right) + self.px(left), mark.height), (0, 0, 0, 0))
        image.alpha_composite(mark, (self.px(left), 0))
        return image

    # ── 开关、分段控件 ──────────────────────────────────────────
    def _toggles(self):
        style, painter, px = self.style, self.painter, self.px
        switch = lambda on, hover=False, disabled=False, ring=False: self.photo(
            ('switch', on, hover, disabled, ring), lambda: painter.switch(on, hover, disabled, ring))
        self._element('Switch.indicator', [
            ('disabled selected', switch(True, disabled=True)),
            ('disabled', switch(False, disabled=True)),
            ('user1 selected', switch(True, ring=True)),
            ('user1', switch(False, ring=True)),
            ('active selected', switch(True, hover=True)),
            ('active', switch(False, hover=True)),
            ('selected', switch(True)),
            switch(False),
        ], 0, 0, sticky='')
        for surface, color in SURFACES.items():
            name = '%s.Switch.TCheckbutton' % surface
            style.layout(name, [('Checkbutton.background', {'sticky': 'nsew', 'children': [
                ('Switch.indicator', {'sticky': ''})]})])
            style.configure(name, background=color, padding=0)
            self._fixed_background(name, color)

        # 分段控件：轨道 + 选中时的白色胶囊
        height, radius = T.CONTROL_HEIGHT, 8
        track_tint = ('#767680', .12)
        self._element('Seg.track', [self.photo(('seg', 'track'), lambda: painter.panel(
            2 * radius + 6, height, radius, track_tint))], px(radius) + 1, 0, grow=(360, 0))
        seg_h, seg_r = height - 4, 6.5
        seg_w = 2 * seg_r + 6

        def segment(fill, border=None, shadow=None, ring=False):
            return lambda: painter.panel(seg_w, seg_h - 2, seg_r, fill, border=border, margin=1, shadow=shadow,
                                         ring=(T.ACCENT, .45) if ring else None, ring_width=1 if ring else 0)
        selected = segment('#FFFFFF', ('#000000', .05), (.6, 1.6, .16))
        self._element('Seg.face', [
            ('disabled selected', self.photo(('seg', 'sel-dis'), segment(('#FFFFFF', .6)))),
            ('disabled', self.photo(('seg', 'blank'), segment(None))),
            ('user1 selected', self.photo(('seg', 'sel-ring'), segment('#FFFFFF', T.ACCENT, (.6, 1.6, .16)))),
            ('selected', self.photo(('seg', 'sel'), selected)),
            ('pressed', self.photo(('seg', 'pressed'), segment(('#000000', .08)))),
            ('user1', self.photo(('seg', 'ring'), segment(('#000000', .03), T.ACCENT))),
            ('active', self.photo(('seg', 'hover'), segment(('#000000', .04)))),
            self.photo(('seg', 'blank'), segment(None)),
        ], px(seg_r) + 2, 1, grow=(160, 0))
        line = self.linespace('body')
        pad_y = max(0, (px(seg_h) - 2 - line) // 2)
        for surface, color in SURFACES.items():
            frame = '%s.Segmented.TFrame' % surface
            style.layout(frame, [('Frame.background', {'sticky': 'nsew', 'children': [
                ('Seg.track', {'sticky': 'nsew'})]})])
            style.configure(frame, background=color, padding=px(2))
            self._fixed_background(frame, color)
            track = mix(color, '#767680', .12)
            radio = '%s.Segment.TRadiobutton' % surface
            style.layout(radio, [('Radiobutton.background', {'sticky': 'nsew', 'children': [
                ('Seg.face', {'sticky': 'nsew', 'children': [
                    ('Radiobutton.padding', {'sticky': 'nsew', 'children': [
                        ('Radiobutton.label', {'sticky': 'nsew'})]})]})]})])
            style.configure(radio, background=track, foreground=T.TEXT, font=self.fonts['body'],
                            padding=(px(12), pad_y), anchor='center')
            style.map(radio, foreground=[('disabled', T.TEXT_TERTIARY), ('!disabled', T.TEXT)])
            self._fixed_background(radio, track)

    # ── 卡片、横幅 ──────────────────────────────────────────────
    def _containers(self):
        style, painter, px = self.style, self.painter, self.px
        r, m = T.CARD_RADIUS, T.CARD_MARGIN
        size = 2 * (r + m) + 6
        card = self.photo(('card',), lambda: painter.panel(size - 2 * m, size - 2 * m, r, '#FFFFFF',
                                                           border=('#E5E7EB', 1.0), margin=m, shadow=(0, 2, .035)))
        self._element('Card.face', [card], px(r) + px(m) + 2, 0, grow=(1100, 560))
        for surface in ('window', 'side'):
            name = '%s.Card.TFrame' % surface
            style.layout(name, [('Frame.background', {'sticky': 'nsew', 'children': [('Card.face', {'sticky': 'nsew'})]})])
            style.configure(name, background=SURFACES[surface], padding=px(m))
            self._fixed_background(name, SURFACES[surface])
        for tone, (ink, tint) in T.TONES.items():
            element = 'Banner.%s.face' % tone
            image = self.photo(('banner', tone), lambda tint=tint, ink=ink: painter.panel(
                26, 26, 10, tint, border=(ink, .20)))
            self._element(element, [image], px(10) + 1, 0, grow=(1000, 90))
            for surface in ('window', 'card'):
                name = '%s.Banner.%s.TFrame' % (surface, tone)
                style.layout(name, [('Frame.background', {'sticky': 'nsew', 'children': [(element, {'sticky': 'nsew'})]})])
                style.configure(name, background=SURFACES[surface], padding=(px(14), px(10)))
                self._fixed_background(name, SURFACES[surface])
        # 侧栏品牌区下方的分隔线等用纯色 Frame 即可，无需元素

    def _chips(self):
        style, painter, px = self.style, self.painter, self.px
        pad_y = px(2)
        line = self.linespace('caption_bold')
        height_px = line + 2 * pad_y
        height = height_px / self.scale
        self.chip_height = height_px
        for tone, (ink, tint) in list(T.TONES.items()) + [('solid', (T.ACCENT, T.ACCENT))]:
            element = 'Chip.%s.face' % tone
            fill = tint
            image = self.photo(('chip', tone, height_px), lambda fill=fill: painter.panel(
                height + 6, height, height / 2, fill))
            self._element(element, [image], max(1, height_px // 2), 0, grow=(200, 0))
            for surface, color in SURFACES.items():
                name = '%s.Chip.%s.TLabel' % (surface, tone)
                style.layout(name, [('Label.background', {'sticky': 'nsew', 'children': [
                    (element, {'sticky': 'nsew', 'children': [
                        ('Label.padding', {'sticky': 'nsew', 'children': [('Label.label', {'sticky': 'nsew'})]})]})]})])
                style.configure(name, background=color, foreground='#FFFFFF' if tone == 'solid' else ink,
                                font=self.fonts['caption_bold'], padding=(px(8), pad_y), anchor='center')
                self._fixed_background(name, color)

    # ── 结果表格 ────────────────────────────────────────────────
    def _table(self):
        style, painter, px = self.style, self.painter, self.px
        heading = self.photo(('heading',), lambda: painter.bottom_rule(12, 28, T.SURFACE, T.SEPARATOR))
        self._element('Results.heading.face', [heading], (2, 2, 2, max(2, px(2))), 0, grow=(320, 0))
        name = 'Results.Treeview'
        style.layout(name, [('Treeview.background', {'sticky': 'nswe', 'children': [
            ('Treeview.padding', {'sticky': 'nswe', 'children': [('Treeview.treearea', {'sticky': 'nswe'})]})]})])
        style.configure(name, background=T.SURFACE, fieldbackground=T.SURFACE, foreground=T.TEXT,
                        font=self.fonts['body'], rowheight=px(34), padding=0, borderwidth=0, indent=0)
        style.map(name, background=[('selected', 'focus', T.ROW_SELECTED), ('selected', '#E4E4E9')],
                  foreground=[('selected', T.TEXT)])
        style.layout(name + '.Item', [('Treeitem.padding', {'sticky': 'nswe', 'children': [
            ('Treeitem.image', {'side': 'left', 'sticky': ''}),
            ('Treeitem.text', {'side': 'left', 'sticky': ''})]})])
        style.configure(name + '.Item', padding=(px(12), 0, 0, 0))
        style.configure(name + '.Cell', padding=(px(12), 0))
        style.layout(name + '.Heading', [('Treeheading.cell', {'sticky': 'nswe'}),
            ('Treeheading.border', {'sticky': 'nswe', 'children': [('Results.heading.face', {'sticky': 'nswe', 'children': [
            ('Treeheading.padding', {'sticky': 'nswe', 'children': [
                ('Treeheading.image', {'side': 'right', 'sticky': ''}),
                ('Treeheading.text', {'sticky': 'we'})]})]})]})])
        style.configure(name + '.Heading', background=T.SURFACE, foreground=T.TEXT_SECONDARY,
                        font=self.fonts['caption_bold'], padding=(px(12), px(7)), relief='raised', borderwidth=px(2),
                        bordercolor='#8B96A8', lightcolor='#8B96A8', darkcolor='#8B96A8')
        style.map(name + '.Heading', foreground=[('active', T.TEXT), ('!active', T.TEXT_SECONDARY)])
        self._fixed_background(name + '.Heading', T.SURFACE)
        self.status_dots = {tone: self.photo(('dot', tone), lambda ink=ink: painter.dot(8, ink, box=(18, 12), x=1))
                            for tone, (ink, _) in T.TONES.items()}

    # ── 细滚动条 ────────────────────────────────────────────────
    def _scrollbars(self):
        style, painter, px = self.style, self.painter, self.px
        width = 12
        style.configure('Results.Horizontal.TScrollbar', background='#8794A8', troughcolor='#E2E7EE',
            bordercolor='#65748B', lightcolor='#65748B', darkcolor='#65748B',
            arrowsize=px(17), borderwidth=px(2))
        style.map('Results.Horizontal.TScrollbar', background=[('active','#546B8D'),('pressed','#40597B')])

        def thumb(alpha):
            return lambda: painter.panel(6, 22, 3, ('#000000', alpha), margin=0)

        def padded(alpha):
            def build():
                from PIL import Image
                core = thumb(alpha)()
                image = Image.new('RGBA', (px(width), core.height + 2 * px(2)), (0, 0, 0, 0))
                image.alpha_composite(core, ((image.width - core.width) // 2, px(2)))
                return image
            return build
        self._element('Vertical.Scrollbar.thumb', [
            ('pressed', self.photo(('thumb', 'pressed'), padded(.45))),
            ('active', self.photo(('thumb', 'hover'), padded(.36))),
            self.photo(('thumb', 'normal'), padded(.24)),
        ], (0, px(5), 0, px(5)), 0, grow=(0, 560))
        for surface, color in SURFACES.items():
            name = '%s.Slim.Vertical.TScrollbar' % surface
            style.layout(name, [('Vertical.Scrollbar.trough', {'sticky': 'ns', 'children': [
                ('Vertical.Scrollbar.thumb', {'expand': '1', 'sticky': 'nswe'})]})])
            style.configure(name, troughcolor=color, background=color, bordercolor=color, lightcolor=color,
                            darkcolor=color, borderwidth=0, relief='flat', arrowsize=px(width), gripcount=0)
            style.map(name, background=[('!disabled', color)], troughcolor=[('!disabled', color)])

    # ── 选项数据库：下拉列表与菜单 ─────────────────────────────
    def _option_database(self):
        root = self.root
        body = str(self.fonts['body'])
        for pattern, value in (
                ('*TCombobox*Listbox.font', body),
                ('*TCombobox*Listbox.background', T.SURFACE),
                ('*TCombobox*Listbox.foreground', T.TEXT),
                ('*TCombobox*Listbox.selectBackground', T.ACCENT),
                ('*TCombobox*Listbox.selectForeground', '#FFFFFF'),
                ('*TCombobox*Listbox.borderWidth', 0),
                ('*TCombobox*Listbox.highlightThickness', 0),
                ('*TCombobox*Listbox.relief', 'flat'),
                ('*TCombobox*Listbox.activeStyle', 'none'),
                ('*Menu.font', body),
                ('*Menu.background', T.SURFACE),
                ('*Menu.foreground', T.TEXT),
                ('*Menu.activeBackground', T.ACCENT),
                ('*Menu.activeForeground', '#FFFFFF'),
                ('*Menu.relief', 'flat'),
        ):
            root.option_add(pattern, value)
        self.style.configure('ComboboxPopdownFrame', background=T.SURFACE, relief='solid', borderwidth=1,
                             bordercolor=T.BORDER, lightcolor=T.BORDER, darkcolor=T.BORDER)
        for surface, color in SURFACES.items():
            self.style.configure('%s.Plain.TLabel' % surface, background=color)
