"""可复用控件。全部基于 ttk 主题元素或画布，不依赖第三方 GUI 库。"""
import tkinter as tk
from tkinter import ttk

from . import tokens as T
from .assets import png_data
from .theme import SURFACES


# ── 全局行为 ──────────────────────────────────────────────────────
class FocusTracker:
    """只有键盘导航（Tab）时才显示按钮、开关、分段控件的焦点环（ttk 状态 user1）。"""

    def __init__(self, root):
        self.keyboard = False
        root.bind_all('<KeyPress-Tab>', self._key, add='+')
        root.bind_all('<<PrevWindow>>', self._key, add='+')
        root.bind_all('<ButtonPress>', self._pointer, add='+')
        root.bind_all('<FocusIn>', self._focus_in, add='+')
        root.bind_all('<FocusOut>', self._focus_out, add='+')

    def _key(self, _event):
        self.keyboard = True

    def _pointer(self, _event):
        self.keyboard = False

    def _focus_in(self, event):
        widget = event.widget
        if self.keyboard and isinstance(widget, ttk.Widget):
            try:
                widget.state(['user1'])
            except tk.TclError:
                pass

    @staticmethod
    def _focus_out(event):
        widget = event.widget
        if isinstance(widget, ttk.Widget):
            try:
                widget.state(['!user1'])
            except tk.TclError:
                pass


def install_behaviours(root):
    """焦点环与滚轮路由；每个根窗口安装一次。"""
    if getattr(root, '_parcel_behaviours', None) is None:
        root._parcel_behaviours = (FocusTracker(root), _WheelRouter(root))
    return root._parcel_behaviours


class _WheelRouter:
    """滚轮滚动指针下最近的 ScrollArea（避免每个区域各自 bind_all）。"""

    def __init__(self, root):
        self.root = root
        root.bind_all('<MouseWheel>', self.route, add='+')
        root.bind_all('<Button-4>', self.route, add='+')
        root.bind_all('<Button-5>', self.route, add='+')

    def route(self, event):
        try:
            widget = self.root.winfo_containing(event.x_root, event.y_root)
        except (KeyError, tk.TclError):
            return None
        while widget is not None:
            area = getattr(widget, '_scroll_area', None)
            if area is not None:
                area.wheel(event)
                return 'break'
            widget = getattr(widget, 'master', None)
        return None


def focus_visible(widget):
    behaviours = getattr(widget.winfo_toplevel(), '_parcel_behaviours', None)
    return bool(behaviours and behaviours[0].keyboard)


# ── 布局容器 ──────────────────────────────────────────────────────
class Card(ttk.Frame):
    """白色圆角卡片（柔和阴影）。标题行可带彩色图标方块与右侧附加控件，内容放进 self.body。"""

    def __init__(self, parent, theme, title=None, caption=None, icon=None, tile='blue',
                 surface='window', padding=(18, 16)):
        super().__init__(parent, style='%s.Card.TFrame' % surface)
        px = theme.px
        self.theme = theme
        self.inner = ttk.Frame(self, style='card.TFrame', padding=(px(padding[0]), px(padding[1])))
        self.inner.pack(fill='both', expand=True)
        self.inner.columnconfigure(0, weight=1)
        row = 0
        self.accessory = None
        self.caption_label = None
        if title:
            head = ttk.Frame(self.inner, style='card.TFrame')
            head.grid(row=0, column=0, sticky='ew', pady=(0, px(10)))
            head.columnconfigure(1, weight=1)
            if icon:
                ttk.Label(head, image=theme.tile(icon, tile, 28), style='card.TLabel').grid(
                    row=0, column=0, rowspan=2, sticky='w', padx=(0, px(12)))
            self.title_label = ttk.Label(head, text=title, style=theme.label_style('headline', 'primary', 'card'))
            self.title_label.grid(row=0, column=1, sticky='sw' if caption else 'w')
            if caption:
                self.caption_label = ttk.Label(head, text=caption, style=theme.label_style('caption', 'secondary', 'card'))
                self.caption_label.grid(row=1, column=1, sticky='nw', pady=(px(1), 0))
            self.accessory = ttk.Frame(head, style='card.TFrame')
            self.accessory.grid(row=0, column=2, rowspan=2, sticky='e', padx=(px(12), 0))
            self.head = head
            row = 1
        self.body = ttk.Frame(self.inner, style='card.TFrame')
        self.body.grid(row=row, column=0, sticky='nsew')
        self.inner.rowconfigure(row, weight=1)
        self.body.columnconfigure(0, weight=1)


class CollapsibleSection(ttk.Frame):
    """可折叠白底卡片区块：点击标题栏展开或收起次要配置，保持主界面简洁。"""

    def __init__(self, parent, theme, title, caption=None, icon='sliders', tile='gray',
                 expanded=False, surface='window', padding=(18, 12)):
        super().__init__(parent, style='%s.Card.TFrame' % surface)
        px = theme.px
        self.theme = theme
        self.expanded = bool(expanded)
        self.inner = ttk.Frame(self, style='card.TFrame', padding=(px(padding[0]), px(padding[1])))
        self.inner.pack(fill='both', expand=True)
        self.inner.columnconfigure(0, weight=1)

        head = ttk.Frame(self.inner, style='card.TFrame', cursor='hand2')
        head.grid(row=0, column=0, sticky='ew')
        head.columnconfigure(1, weight=1)
        if icon:
            ic = ttk.Label(head, image=theme.tile(icon, tile, 26), style='card.TLabel', cursor='hand2')
            ic.grid(row=0, column=0, rowspan=2, sticky='w', padx=(0, px(12)))
        else:
            ic = None
        t_lbl = ttk.Label(head, text=title, style=theme.label_style('headline', 'primary', 'card'), cursor='hand2')
        t_lbl.grid(row=0, column=1, sticky='sw' if caption else 'w')
        c_lbl = None
        if caption:
            c_lbl = ttk.Label(head, text=caption, style=theme.label_style('caption', 'secondary', 'card'), cursor='hand2')
            c_lbl.grid(row=1, column=1, sticky='nw', pady=(px(1), 0))
        self.toggle_btn = button(head, theme, '收起 ▴' if self.expanded else '展开 ▾', self.toggle, 'plain', 'card')
        self.toggle_btn.grid(row=0, column=2, rowspan=2, sticky='e', padx=(px(12), 0))

        self.sep = separator(self.inner)
        self.sep.grid(row=1, column=0, sticky='ew', pady=(px(10), px(10)))
        self.body = ttk.Frame(self.inner, style='card.TFrame')
        self.body.grid(row=2, column=0, sticky='nsew')
        self.body.columnconfigure(0, weight=1)

        for w in (head, ic, t_lbl, c_lbl):
            if w is not None:
                w.bind('<Button-1>', lambda _e: self.toggle(), add='+')
        self.set_expanded(self.expanded)

    def set_expanded(self, expanded):
        self.expanded = bool(expanded)
        if self.expanded:
            self.sep.grid()
            self.body.grid()
            self.toggle_btn.configure(text='收起 ▴')
        else:
            self.sep.grid_remove()
            self.body.grid_remove()
            self.toggle_btn.configure(text='展开 ▾')

    def toggle(self):
        self.set_expanded(not self.expanded)


def separator(parent, color=T.SEPARATOR, orient='horizontal'):
    """1 像素细线（tk.Frame 比 ttk.Separator 更清晰可控）。"""
    if orient == 'horizontal':
        return tk.Frame(parent, height=1, background=color, borderwidth=0, highlightthickness=0)
    return tk.Frame(parent, width=1, background=color, borderwidth=0, highlightthickness=0)


class FormList:
    """设置风格的分组列表：左侧标题与说明，右侧控件，行间细分隔线。"""

    def __init__(self, parent, theme, label_width=196):
        self.parent, self.theme = parent, theme
        self.rows = 0
        parent.columnconfigure(0, minsize=theme.px(label_width), weight=0)
        parent.columnconfigure(1, weight=1)

    def add(self, title, control, caption=None, stretch=False):
        px, theme = self.theme.px, self.theme
        base = self.rows * 2
        if self.rows:
            separator(self.parent).grid(row=base - 1, column=0, columnspan=2, sticky='ew')
        label = ttk.Frame(self.parent, style='card.TFrame')
        label.grid(row=base, column=0, sticky='w', pady=px(8), padx=(0, px(16)))
        ttk.Label(label, text=title, style=theme.label_style('body', 'primary', 'card')).pack(anchor='w')
        caption_label = None
        if caption:
            caption_label = ttk.Label(label, text=caption, style=theme.label_style('caption', 'secondary', 'card'))
            caption_label.pack(anchor='w', pady=(px(1), 0))
        control.grid(row=base, column=1, sticky='ew' if stretch else 'e', pady=px(8))
        self.rows += 1
        return caption_label


class ScrollArea(ttk.Frame):
    """可纵向滚动的区域；内容不超出时隐藏滚动条，滚动条悬浮在右侧留白中。"""

    def __init__(self, parent, theme, surface='window', gutter=14):
        super().__init__(parent, style='%s.TFrame' % surface)
        px = theme.px
        self.canvas = tk.Canvas(self, background=SURFACES[surface], highlightthickness=0, borderwidth=0,
                                yscrollincrement=px(24))
        self.canvas.pack(fill='both', expand=True)
        self.body = ttk.Frame(self.canvas, style='%s.TFrame' % surface, padding=(0, 0, px(gutter), 0))
        self._window = self.canvas.create_window(0, 0, window=self.body, anchor='nw')
        self.bar = ttk.Scrollbar(self, orient='vertical', style='%s.Slim.Vertical.TScrollbar' % surface,
                                 command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._scrolled)
        self.canvas._scroll_area = self
        self.body._scroll_area = self
        self._scroll_area = self
        self.body.bind('<Configure>', self._sync, add='+')
        self.canvas.bind('<Configure>', self._sync, add='+')
        self._bar_visible = False

    def _sync(self, _event=None):
        width = self.canvas.winfo_width()
        if width > 1:
            self.canvas.itemconfigure(self._window, width=width)
        height = self.body.winfo_reqheight()
        view = self.canvas.winfo_height()
        self.canvas.configure(scrollregion=(0, 0, width, max(height, view)))
        needed = height > view + 1
        if needed and not self._bar_visible:
            self.bar.place(relx=1.0, rely=0, relheight=1.0, anchor='ne')
        elif not needed and self._bar_visible:
            self.bar.place_forget()
            self.canvas.yview_moveto(0)
        self._bar_visible = needed

    def _scrolled(self, first, last):
        self.bar.set(first, last)

    @property
    def scrollable(self):
        return self._bar_visible

    def wheel(self, event):
        if not self._bar_visible:
            return
        if getattr(event, 'num', None) == 4:
            steps = -1
        elif getattr(event, 'num', None) == 5:
            steps = 1
        else:
            delta = event.delta
            steps = -int(delta / 120) if abs(delta) >= 120 else (-1 if delta > 0 else 1)
        self.canvas.yview_scroll(steps * 2, 'units')

    def see(self, widget):
        """滚动到 widget 可见。"""
        self.update_idletasks()
        top = widget.winfo_rooty() - self.body.winfo_rooty()
        bottom = top + widget.winfo_height()
        total = max(1, self.body.winfo_reqheight())
        view_top = self.canvas.canvasy(0)
        view_height = self.canvas.winfo_height()
        margin = 24
        if top < view_top:
            self.canvas.yview_moveto(max(0, top - margin) / total)
        elif bottom > view_top + view_height:
            self.canvas.yview_moveto(max(0, bottom + margin - view_height) / total)


# ── 基础控件 ──────────────────────────────────────────────────────
def button(parent, theme, text='', command=None, kind='secondary', surface='card', icon=None,
           large=False, compound='left', width=None, takefocus=True, icon_color=None):
    """创建主题按钮；kind: primary/secondary/danger/plain/quiet；icon 为图标名。"""
    size = 'Large' if large else ''
    style = '%s.%s%s.TButton' % (surface, kind, size)
    options = {'text': text, 'command': command, 'style': style, 'takefocus': takefocus}
    if width is not None:
        options['width'] = width
    if icon:
        color = icon_color or {'primary': '#FFFFFF', 'secondary': T.TEXT, 'danger': T.DANGER,
                               'plain': T.ACCENT, 'quiet': T.TEXT_SECONDARY}[kind]
        disabled = {'primary': '#FFFFFF', 'plain': T.ACCENT_DISABLED}.get(kind, T.TEXT_TERTIARY)
        glyph = 17 if large else 15
        options['image'] = (theme.icon(icon, color, glyph), 'disabled', theme.icon(icon, disabled, glyph))
        options['compound'] = compound if text else 'image'
    return ttk.Button(parent, **options)


class PlaceholderEntry(ttk.Entry):
    """带占位提示的输入框；提示是浮在框内的标签，不会写进变量。"""

    def __init__(self, parent, theme, variable, placeholder='', surface='card', width=None, justify='left'):
        options = {'textvariable': variable, 'style': '%s.Field.TEntry' % surface, 'justify': justify}
        if width is not None:
            options['width'] = width
        super().__init__(parent, **options)
        self.theme, self.variable = theme, variable
        self._hint = ttk.Label(self, text=placeholder, style=theme.label_style('body', 'tertiary', 'card'),
                               cursor='xterm')
        self._hint.bind('<Button-1>', lambda _e: self.focus_set())
        self._trace = variable.trace_add('write', lambda *_: self._update())
        self.bind('<FocusIn>', lambda _e: self._update(), add='+')
        self.bind('<FocusOut>', lambda _e: self._update(), add='+')
        self.bind('<Destroy>', self._untrace, add='+')
        self.after_idle(self._update)

    def _untrace(self, event):
        if event.widget is self:
            try:
                self.variable.trace_remove('write', self._trace)
            except (tk.TclError, ValueError):
                pass

    def _update(self):
        try:
            empty = not self.variable.get()
            focused = self.focus_get() is self
        except (tk.TclError, KeyError):
            return
        if empty and not focused and not self.instate(['disabled']):
            self._hint.place(x=self.theme.field_inner + self.theme.px(9) + 1, rely=.5, anchor='w')
        else:
            self._hint.place_forget()
        if not focused and not empty:
            self.xview_moveto(1.0)  # 长路径显示末尾（文件名）

    def set_invalid(self, invalid):
        self.state(['invalid'] if invalid else ['!invalid'])


class PathField(ttk.Frame):
    """路径输入框 + “选择…”按钮。"""

    def __init__(self, parent, theme, variable, placeholder, command, surface='card', button_text='选择…'):
        super().__init__(parent, style='%s.TFrame' % surface)
        self.columnconfigure(0, weight=1)
        self.entry = PlaceholderEntry(self, theme, variable, placeholder, surface)
        self.entry.grid(row=0, column=0, sticky='ew')
        self.button = button(self, theme, button_text, command, 'secondary', surface)
        self.button.grid(row=0, column=1, padx=(theme.px(6), 0))

    def set_invalid(self, invalid):
        self.entry.set_invalid(invalid)


class Switch(ttk.Checkbutton):
    """iOS 风格开关（BooleanVar）。"""

    def __init__(self, parent, theme, variable, surface='card', command=None):
        super().__init__(parent, variable=variable, onvalue=True, offvalue=False, command=command,
                         style='%s.Switch.TCheckbutton' % surface, takefocus=True)


class Segmented(ttk.Frame):
    """分段控件：轨道 + 等宽选项；options 为 [(值, 文字)]，可随时替换。"""

    def __init__(self, parent, theme, variable, options, surface='card', command=None, min_width=None):
        super().__init__(parent, style='%s.Segmented.TFrame' % surface)
        self.theme, self.variable, self.surface, self.command = theme, variable, surface, command
        self.min_width = min_width
        self.buttons = []
        self._choices = ()
        self._disabled = False
        self.set_options(options)

    def set_options(self, options):
        options = tuple((str(value), str(text)) for value, text in options)
        if options == self._choices:
            return
        if len(options) == len(self._choices) and [v for v, _ in options] == [v for v, _ in self._choices]:
            for widget, (_, text) in zip(self.buttons, options):
                widget.configure(text=text)
            self._choices = options
            return
        for widget in self.buttons:
            widget.destroy()
        self.buttons = []
        for index, (value, text) in enumerate(options):
            widget = ttk.Radiobutton(self, text=text, value=value, variable=self.variable, command=self.command,
                                     style='%s.Segment.TRadiobutton' % self.surface, takefocus=True)
            widget.grid(row=0, column=index, sticky='nsew')
            self.columnconfigure(index, weight=1, uniform='segment',
                                 minsize=self.theme.px(self.min_width) if self.min_width else 0)
            if self._disabled:
                widget.state(['disabled'])
            self.buttons.append(widget)
        self._choices = options

    def set_enabled(self, enabled):
        self._disabled = not enabled
        for widget in self.buttons:
            widget.state(['!disabled'] if enabled else ['disabled'])

    @property
    def values(self):
        return [value for value, _ in self._choices]


class Stepper(ttk.Frame):
    """数字步进器：[−] 数值 [+]；键盘 ↑/↓ 增减，越界或非数字时整框标红。"""

    def __init__(self, parent, theme, variable, minimum, maximum, step=1, width=5, surface='card',
                 decimals=0, on_change=None):
        super().__init__(parent, style='%s.FieldBox.TFrame' % surface)
        self.theme, self.variable = theme, variable
        self.minimum, self.maximum, self.step, self.decimals = minimum, maximum, step, decimals
        self.on_change = on_change
        self.minus = button(self, theme, '', self.decrement, 'quiet', 'card', icon='minus', takefocus=False)
        self.minus.configure(style='card.quietInline.TButton')
        self.entry = ttk.Entry(self, textvariable=variable, width=width, justify='center', style='Bare.TEntry')
        self.plus = button(self, theme, '', self.increment, 'quiet', 'card', icon='plus', takefocus=False)
        self.plus.configure(style='card.quietInline.TButton')
        self.minus.grid(row=0, column=0, sticky='ns', padx=(theme.px(1), 0))
        self.entry.grid(row=0, column=1, sticky='nsew')
        self.plus.grid(row=0, column=2, sticky='ns', padx=(0, theme.px(1)))
        self.rowconfigure(0, weight=1)
        self.entry.bind('<FocusIn>', lambda _e: self.state(['focus']), add='+')
        self.entry.bind('<FocusOut>', self._focus_out, add='+')
        self.entry.bind('<Up>', lambda _e: (self.increment(), 'break')[1])
        self.entry.bind('<Down>', lambda _e: (self.decrement(), 'break')[1])
        self._trace = variable.trace_add('write', lambda *_: self._validate())
        self.bind('<Destroy>', self._untrace, add='+')
        self._validate()

    def _untrace(self, event):
        if event.widget is self:
            try:
                self.variable.trace_remove('write', self._trace)
            except (tk.TclError, ValueError):
                pass

    def _focus_out(self, _event):
        self.state(['!focus'])
        value = self.value()
        if value is not None:  # 规范显示（如 5.0 → 5）
            text = self._format(value)
            if text != self.variable.get():
                self.variable.set(text)

    def _format(self, value):
        if self.decimals:
            text = ('%.' + str(self.decimals) + 'f') % value
            return text.rstrip('0').rstrip('.') if '.' in text else text
        return str(int(round(value)))

    def value(self):
        text = self.variable.get().strip()
        try:
            value = float(text) if self.decimals else int(text)
        except ValueError:
            return None
        if value != value or not self.minimum <= value <= self.maximum:
            return None
        return value

    def _validate(self):
        value = self.value()
        self.state(['!invalid'] if value is not None else ['invalid'])
        current = value if value is not None else None
        self.minus.state(['disabled'] if current is not None and current <= self.minimum else ['!disabled'])
        self.plus.state(['disabled'] if current is not None and current >= self.maximum else ['!disabled'])
        if self.on_change:
            self.on_change()

    def _nudge(self, direction):
        value = self.value()
        if value is None:
            try:
                value = float(self.variable.get())
            except ValueError:
                value = self.minimum
        value = min(self.maximum, max(self.minimum, value + direction * self.step))
        self.variable.set(self._format(value))

    def increment(self):
        self._nudge(1)

    def decrement(self):
        self._nudge(-1)

    def focus_set(self):
        self.entry.focus_set()


class FieldSelect(ttk.Combobox):
    """字段下拉框。变量里存字段名或空串；空值显示“请选择…”或“— 不使用 —”。"""

    NONE = '— 不使用 —'

    def __init__(self, parent, theme, variable, required=False, surface='card', width=26):
        self.display = tk.StringVar()
        super().__init__(parent, textvariable=self.display, state='readonly', width=width,
                         style='%s.FieldEmpty.TCombobox' % surface, takefocus=True, height=12)
        self.theme, self.variable, self.required, self.surface = theme, variable, required, surface
        self.empty_text = '请选择字段…' if required else self.NONE
        self.fields = []
        self._syncing = False
        self._trace = variable.trace_add('write', lambda *_: self._from_variable())
        self.bind('<<ComboboxSelected>>', self._picked, add='+')
        for sequence in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self.bind(sequence, self._wheel)  # 不让滚轮悄悄改字段
        self.bind('<Destroy>', self._untrace, add='+')
        self.set_fields([])

    def _untrace(self, event):
        if event.widget is self:
            try:
                self.variable.trace_remove('write', self._trace)
            except (tk.TclError, ValueError):
                pass

    def _wheel(self, event):
        behaviours = getattr(self.winfo_toplevel(), '_parcel_behaviours', None)
        if behaviours:
            behaviours[1].route(event)
        return 'break'

    def set_fields(self, fields):
        self.fields = list(fields)
        values = list(self.fields) if self.required else [self.NONE, *self.fields]
        self.configure(values=values)
        self._from_variable()

    def _from_variable(self):
        if self._syncing:
            return
        value = self.variable.get()
        self.display.set(value if value else self.empty_text)
        empty = not value
        self.configure(style='%s.%s.TCombobox' % (self.surface, 'FieldEmpty' if empty else 'Field'))

    def _picked(self, _event=None):
        text = self.display.get()
        self._syncing = True
        try:
            self.variable.set('' if text == self.NONE else text)
        finally:
            self._syncing = False
        self._from_variable()
        self.selection_clear()

    def set_invalid(self, invalid):
        self.state(['invalid'] if invalid else ['!invalid'])


class Chip(ttk.Label):
    """胶囊标签：tone 取 accent/ok/warn/bad/muted/solid。"""

    def __init__(self, parent, theme, text='', tone='muted', surface='card', icon=None):
        self.surface = surface
        super().__init__(parent, text=text, style='%s.Chip.%s.TLabel' % (surface, tone))
        self.theme = theme
        if icon:
            self.set(text, tone, icon)

    def set(self, text=None, tone=None, icon=None):
        options = {}
        if text is not None:
            options['text'] = text
        if tone is not None:
            options['style'] = '%s.Chip.%s.TLabel' % (self.surface, tone)
        if icon is not None:
            ink = '#FFFFFF' if tone == 'solid' else T.TONES.get(tone or 'muted', (T.MUTED,))[0]
            options['image'] = self.theme.icon(icon, ink, 12, stroke=2.2) if icon else ''
            options['compound'] = 'left'
        self.configure(**options)


class StatusLine(ttk.Frame):
    """图标 + 文字的一行状态说明。"""

    ICONS = {'ok': 'check', 'warn': 'alert', 'bad': 'alert', 'muted': 'info', 'accent': 'info'}

    def __init__(self, parent, theme, surface='card', wrap=640):
        super().__init__(parent, style='%s.TFrame' % surface)
        self.theme, self.surface = theme, surface
        self.icon = ttk.Label(self, style='%s.TLabel' % surface)
        self.icon.grid(row=0, column=0, sticky='nw', padx=(0, theme.px(6)), pady=(theme.px(2), 0))
        self._wrap = theme.px(wrap)
        self.text = ttk.Label(self, style=theme.label_style('secondary', 'secondary', surface),
                              wraplength=self._wrap, justify='left')
        self.text.grid(row=0, column=1, sticky='w')
        self.columnconfigure(1, weight=1)
        self.bind('<Configure>', self._resize, add='+')

    def _resize(self, event):
        """折行宽度跟随实际宽度，窄窗口下文字不被截断。"""
        width = max(self.theme.px(120), event.width - self.icon.winfo_reqwidth() - self.theme.px(8))
        if abs(width - self._wrap) > 2:
            self._wrap = width
            self.text.configure(wraplength=width)

    def set(self, tone, text):
        color = {'muted': T.TEXT_SECONDARY, 'accent': T.ACCENT}.get(tone, T.TONES.get(tone, (T.TEXT_SECONDARY,))[0])
        self.icon.configure(image=self.theme.icon(self.ICONS.get(tone, 'info'), color, 14, stroke=2))
        text_color = 'secondary' if tone in ('muted', 'accent') else tone
        self.text.configure(text=text, style=self.theme.label_style('secondary', text_color, self.surface))


class Banner(ttk.Frame):
    """页面顶部的提示横幅（浅色底）。show() 显示，hide() 隐藏；可带一个操作按钮。"""

    def __init__(self, parent, theme, surface='window'):
        super().__init__(parent, style='%s.Banner.warn.TFrame' % surface)
        self.theme, self.surface = theme, surface
        self.columnconfigure(1, weight=1)
        self.icon = ttk.Label(self)
        self.icon.grid(row=0, column=0, rowspan=2, sticky='nw', padx=(0, theme.px(10)), pady=(theme.px(1), 0))
        self.title = ttk.Label(self)
        self.title.grid(row=0, column=1, sticky='w')
        self.message = ttk.Label(self, justify='left')
        self.message.grid(row=1, column=1, sticky='w')
        self.action = None
        self.close = None
        self.visible = False
        self._grid = None
        self._wrap = theme.px(640)
        self.bind('<Configure>', lambda _e: self._fit(), add='+')

    def _fit(self):
        px = self.theme.px
        width = self.winfo_width()
        if width <= 1:
            return
        extra = sum(widget.winfo_reqwidth() + px(12) for widget in (self.action, self.close) if widget is not None)
        wrap = max(px(200), width - px(28) - self.icon.winfo_reqwidth() - px(10) - extra)
        if abs(wrap - self._wrap) > 2:
            self._wrap = wrap
            self.message.configure(wraplength=wrap)

    def show(self, tone, title, message='', action=None, closable=True):
        theme, px = self.theme, self.theme.px
        ink = T.TONES[tone][0]
        self.configure(style='%s.Banner.%s.TFrame' % (self.surface, tone))
        self.icon.configure(image=theme.icon({'ok': 'check', 'accent': 'info', 'muted': 'info'}.get(tone, 'alert'), ink, 18, stroke=2),
                            style='%s.TLabel' % tone)
        self.title.configure(text=title, style=theme.label_style('body_bold', 'primary', tone))
        self.message.configure(text=message, style=theme.label_style('secondary', 'primary', tone),
                               wraplength=self._wrap)
        if message:
            self.message.grid()
        else:
            self.message.grid_remove()
        for widget in (self.action, self.close):
            if widget is not None:
                widget.destroy()
        self.action = self.close = None
        column = 2
        if action:
            text, command = action
            self.action = button(self, theme, text, command, 'plain', tone)
            self.action.grid(row=0, column=column, rowspan=2, sticky='e', padx=(px(12), 0))
            column += 1
        if closable:
            self.close = button(self, theme, '', self.hide, 'quiet', tone, icon='xmark')
            self.close.grid(row=0, column=column, rowspan=2, sticky='ne', padx=(px(4), 0))
        if self._grid:
            self.grid(**self._grid)
        self.visible = True
        self._fit()

    def place_in(self, **grid):
        """记录网格位置；默认隐藏。"""
        self._grid = grid
        self.grid(**grid)
        self.grid_remove()

    def hide(self):
        self.grid_remove()
        self.visible = False


class EmptyState(ttk.Frame):
    """空状态：浅色圆形插画 + 标题 + 说明。"""

    def __init__(self, parent, theme, icon, title, message, surface='card'):
        super().__init__(parent, style='%s.TFrame' % surface)
        px = theme.px
        halo = theme.photo(('halo', icon), lambda: theme.painter.halo(64, T.ACCENT_TINT, icon, T.ACCENT, 30))
        ttk.Label(self, image=halo, style='%s.TLabel' % surface).pack(pady=(0, px(12)))
        self.title = ttk.Label(self, text=title, style=theme.label_style('headline', 'primary', surface))
        self.title.pack()
        self.message = ttk.Label(self, text=message, style=theme.label_style('secondary', 'secondary', surface),
                                 justify='center', wraplength=px(360))
        self.message.pack(pady=(px(4), 0))


class Toast(ttk.Label):
    """短暂提示（右上角胶囊，约 2.6 秒后消失）。"""

    def __init__(self, parent, theme, surface='window'):
        super().__init__(parent, style='%s.Chip.ok.TLabel' % surface)
        self.theme, self.surface = theme, surface
        self._job = None
        self._grid = None

    def place_in(self, **grid):
        self._grid = grid
        self.grid(**grid)
        self.grid_remove()

    def show(self, text, tone='ok', icon='check', duration=2600):
        ink = T.TONES[tone][0]
        self.configure(text=text, style='%s.Chip.%s.TLabel' % (self.surface, tone),
                       image=self.theme.icon(icon, ink, 12, stroke=2.2), compound='left')
        self.grid()
        if self._job:
            self.after_cancel(self._job)
        self._job = self.after(duration, self.hide)

    def hide(self):
        self._job = None
        self.grid_remove()


# ── 画布控件 ──────────────────────────────────────────────────────
class NavItem(tk.Canvas):
    """侧栏导航项：圆角高亮、图标、文字与尾部徽标（✓、提示点或进度文字）。"""

    def __init__(self, parent, theme, text, icon, command, height=T.NAV_HEIGHT, background=T.SIDEBAR,
                 shortcut=None):
        px = theme.px
        super().__init__(parent, height=px(height), background=background, highlightthickness=0,
                         borderwidth=0, takefocus=True)
        self.theme, self.text, self.icon_name, self.command = theme, text, icon, command
        self.background = background
        self.selected = self.hover = self.pressed = self.focused = False
        self.enabled = True
        self.badge = None
        self.shortcut = shortcut
        for sequence, handler in (('<Enter>', self._enter), ('<Leave>', self._leave),
                                  ('<ButtonPress-1>', self._press), ('<ButtonRelease-1>', self._release),
                                  ('<Return>', self._activate), ('<space>', self._activate),
                                  ('<FocusIn>', self._focus_in), ('<FocusOut>', self._focus_out),
                                  ('<Configure>', lambda _e: self.redraw())):
            self.bind(sequence, handler)

    # 状态
    def set_selected(self, selected):
        if selected != self.selected:
            self.selected = selected
            self.redraw()

    def set_enabled(self, enabled):
        if enabled != self.enabled:
            self.enabled = enabled
            self.configure(takefocus=enabled)
            self.redraw()

    def set_badge(self, badge):
        """badge: None / ('check',) / ('dot', tone) / ('text', '12/40')。"""
        if badge != self.badge:
            self.badge = badge
            self.redraw()

    # 事件
    def _enter(self, _event):
        self.hover = True
        self.redraw()

    def _leave(self, _event):
        self.hover = self.pressed = False
        self.redraw()

    def _press(self, _event):
        if self.enabled:
            self.pressed = True
            self.redraw()

    def _release(self, event):
        inside = 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()
        was = self.pressed
        self.pressed = False
        self.redraw()
        if was and inside and self.enabled and self.command:
            self.command()

    def _activate(self, _event=None):
        if self.enabled and self.command:
            self.command()
        return 'break'

    def _focus_in(self, _event):
        self.focused = focus_visible(self)
        self.redraw()

    def _focus_out(self, _event):
        self.focused = False
        self.redraw()

    # 绘制
    def redraw(self):
        theme, px = self.theme, self.theme.px
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 1:
            return
        self.delete('all')
        inset = px(10)
        logical_w, logical_h = (width - 2 * inset) / theme.scale, height / theme.scale
        fill = None
        if self.selected:
            fill = T.ACCENT
        elif self.enabled and self.pressed:
            fill = ('#000000', .10)
        elif self.enabled and self.hover:
            fill = ('#000000', .055)
        if fill or self.focused:
            ring = (T.ACCENT, .45) if self.focused else None
            key = ('nav', width, height, str(fill), bool(ring))
            image = theme.photo(key, lambda: theme.painter.panel(
                logical_w - (4 if ring else 0), logical_h - (4 if ring else 0), 7, fill,
                margin=2 if ring else 0, ring=ring, ring_width=2 if ring else 0))
            self.create_image(width / 2, height / 2, image=image)
        if self.selected:
            ink, text_color = '#FFFFFF', '#FFFFFF'
        elif not self.enabled:
            ink, text_color = T.TEXT_TERTIARY, T.TEXT_TERTIARY
        else:
            ink, text_color = T.ACCENT, T.TEXT
        x = inset + px(10)
        self.create_image(x, height / 2, image=theme.icon(self.icon_name, ink, 17), anchor='w')
        self.create_text(x + px(26), height / 2, text=self.text, anchor='w', fill=text_color, font=theme.font('body'))
        self._draw_badge(width - inset - px(10), height / 2)

    def _draw_badge(self, right, middle):
        theme = self.theme
        badge = self.badge
        if not badge:
            return
        if badge[0] == 'check':
            color = '#FFFFFF' if self.selected else T.SUCCESS
            glyph = T.ACCENT if self.selected else '#FFFFFF'
            image = theme.photo(('badge-check', color), lambda: theme.painter.badge_circle(15, color, 'check', glyph))
            self.create_image(right, middle, image=image, anchor='e')
        elif badge[0] == 'dot':
            color = '#FFFFFF' if self.selected else T.TONES.get(badge[1], (T.WARNING,))[0]
            image = theme.photo(('badge-dot', color), lambda: theme.painter.badge_circle(8, color))
            self.create_image(right - theme.px(3), middle, image=image, anchor='e')
        elif badge[0] == 'text':
            color = '#FFFFFF' if self.selected else T.TEXT_SECONDARY
            self.create_text(right, middle, text=badge[1], anchor='e', fill=color, font=theme.font('caption'))


class ProgressRing(tk.Canvas):
    """圆形进度：百分比 + 计数；未知进度时旋转；完成/失败时中心显示图标。"""

    def __init__(self, parent, theme, size=92, thickness=8, background=T.SURFACE):
        px = theme.px
        self.diameter, self.thickness = size, thickness
        side = px(size)
        super().__init__(parent, width=side, height=side, background=background, highlightthickness=0, borderwidth=0)
        self.theme = theme
        c = side / 2
        self._ring = self.create_image(c, c)
        self._value = self.create_text(c, c - px(7), text='', font=theme.font('ring'), fill=T.TEXT)
        self._caption = self.create_text(c, c + px(15), text='', font=theme.font('caption'), fill=T.TEXT_SECONDARY)
        self._glyph = self.create_image(c, c)
        self._photo = None
        self._frames = None
        self._spin_job = None
        self._spin_index = 0
        self.show(0, T.ACCENT)

    def _render(self, fraction, color, sweep=None, start=-90.0):
        painter = self.theme.painter
        image = painter.ring(self.diameter, self.thickness, fraction, color, start=start, sweep=sweep)
        return tk.PhotoImage(master=self, data=png_data(image))

    def show(self, fraction, color=T.ACCENT, value='', caption='', glyph=None):
        self.stop_spin()
        self._photo = self._render(fraction, color)
        self.itemconfigure(self._ring, image=self._photo)
        self.itemconfigure(self._value, text=value)
        self.itemconfigure(self._caption, text=caption)
        if glyph:
            name, ink = glyph
            self.itemconfigure(self._glyph, image=self.theme.icon(name, ink, 34, stroke=2.4), state='normal')
        else:
            self.itemconfigure(self._glyph, image='', state='hidden')

    def spin(self, caption=''):
        """未知进度：一段弧旋转。"""
        if self._frames is None:
            count = 24
            self._frames = [self._render(0, T.ACCENT, sweep=100, start=-90 + i * 360 / count) for i in range(count)]
        self.itemconfigure(self._value, text='')
        self.itemconfigure(self._caption, text=caption)
        self.itemconfigure(self._glyph, image='', state='hidden')
        if self._spin_job is None:
            self._tick()

    def _tick(self):
        self.itemconfigure(self._ring, image=self._frames[self._spin_index % len(self._frames)])
        self._spin_index += 1
        self._spin_job = self.after(45, self._tick)

    def stop_spin(self):
        if self._spin_job is not None:
            self.after_cancel(self._spin_job)
            self._spin_job = None

    @property
    def spinning(self):
        return self._spin_job is not None
