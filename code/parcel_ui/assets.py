"""位图资源：圆角面板、阴影、开关、进度环和线性图标。

Tk 的画布与 ttk 主题都不做抗锯齿，这里先用 Pillow 按 4 倍尺寸绘制再缩小，
得到平滑边缘，然后统一转成 PNG 数据交给 tk.PhotoImage（Tk 8.6 原生支持 PNG，
不依赖 PIL.ImageTk）。本模块不导入 tkinter，可单独测试。

除特别说明外，参数均为逻辑像素（96 DPI），由 Painter.px() 换算成屏幕像素。
"""
from base64 import b64encode
from io import BytesIO
import math

from PIL import Image, ImageDraw, ImageFilter

from . import tokens as T

SS = 4  # 超采样倍数
_LANCZOS = Image.Resampling.LANCZOS


def rgba(color, alpha=1.0):
    """'#RRGGBB' → (r, g, b, a)。"""
    color = color.lstrip('#')
    return (int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16), max(0, min(255, round(255 * alpha))))


def mix(color, other, amount):
    """按比例混合两种十六进制颜色，amount=0 返回 color。"""
    a, b = rgba(color), rgba(other)
    return '#%02X%02X%02X' % tuple(round(a[i] + (b[i] - a[i]) * amount) for i in range(3))


def png_data(image):
    """PIL 图像 → base64 PNG 字符串（tk.PhotoImage(data=...) 可直接使用）。"""
    buffer = BytesIO()
    image.save(buffer, format='PNG')
    return b64encode(buffer.getvalue()).decode('ascii')


def fade(image, opacity):
    """整体降低不透明度（用于禁用态）。"""
    if opacity >= 1:
        return image
    red, green, blue, alpha = image.split()
    alpha = alpha.point(lambda value: round(value * opacity))
    return Image.merge('RGBA', (red, green, blue, alpha))


# ── 线性图标：24×24 网格上的简单矢量 ────────────────────────────────
# ('line', 点列) 折线；('loop', 点列) 闭合折线；('circle', 圆心, 半径)；
# ('arc', 圆心, 半径, 起角, 止角)（角度按钟面顺时针，0°=3 点钟）；
# ('dot', 圆心, 半径) 实心圆；('fill', 点列) 实心多边形；('rrect', 左上, 右下, 圆角)；
# ('frect', 左上, 右下, 圆角) 实心圆角矩形；('arrowhead', 尖端, 方向角, 长度)。
ICONS = {
    'map': [('loop', [(3.5, 6), (9, 3.8), (15, 6), (20.5, 3.8), (20.5, 18), (15, 20.2), (9, 18), (3.5, 20.2)]),
            ('line', [(9, 3.8), (9, 18)]), ('line', [(15, 6), (15, 20.2)])],
    'fields': [('rrect', (3.5, 4.5), (20.5, 19.5), 3), ('line', [(7.5, 9), (9, 9)]), ('line', [(11.5, 9), (16.5, 9)]),
               ('line', [(7.5, 12), (9, 12)]), ('line', [(11.5, 12), (16.5, 12)]),
               ('line', [(7.5, 15), (9, 15)]), ('line', [(11.5, 15), (14.5, 15)])],
    'sliders': [('line', [(4, 7.5), (20, 7.5)]), ('line', [(4, 16.5), (20, 16.5)]),
                ('knob', (9, 7.5), 2.6), ('knob', (15, 16.5), 2.6)],
    'play': [('fill', [(8, 5.2), (18.8, 12), (8, 18.8)])],
    'stop': [('frect', (6.5, 6.5), (17.5, 17.5), 2.2)],
    'gallery': [('rrect', (3.5, 5), (20.5, 19), 3), ('line', [(4.2, 16.2), (9, 11.6), (13, 15.4), (15.4, 13), (19.8, 17)]),
                ('dot', (15.5, 9.2), 1.6)],
    'folder': [('loop', [(3.5, 6.2), (9.4, 6.2), (11.4, 8.4), (20.5, 8.4), (20.5, 18.6), (3.5, 18.6)])],
    'doc': [('loop', [(6, 3.5), (13.8, 3.5), (18.5, 8.2), (18.5, 20.5), (6, 20.5)]), ('line', [(13.8, 3.5), (13.8, 8.2), (18.5, 8.2)])],
    'template': [('rrect', (5, 3.5), (19, 20.5), 2.5), ('line', [(8.5, 8), (15.5, 8)]), ('rrect', (8.5, 11), (15.5, 17), 1)],
    'import': [('line', [(12, 3.8), (12, 14)]), ('line', [(8.2, 10.3), (12, 14.1), (15.8, 10.3)]),
               ('line', [(4.5, 14.5), (4.5, 19.5), (19.5, 19.5), (19.5, 14.5)])],
    'export': [('line', [(12, 14.2), (12, 4)]), ('line', [(8.2, 7.8), (12, 4), (15.8, 7.8)]),
               ('line', [(4.5, 14.5), (4.5, 19.5), (19.5, 19.5), (19.5, 14.5)])],
    'check': [('line', [(5.5, 12.5), (10, 17), (18.5, 7.5)])],
    'alert': [('loop', [(12, 3.8), (20.8, 19.4), (3.2, 19.4)]), ('line', [(12, 9.6), (12, 13.6)]), ('dot', (12, 16.5), 1.15)],
    'xmark': [('line', [(7, 7), (17, 17)]), ('line', [(17, 7), (7, 17)])],
    'updown': [('line', [(8.5, 9.5), (12, 6), (15.5, 9.5)]), ('line', [(8.5, 14.5), (12, 18), (15.5, 14.5)])],
    'minus': [('line', [(6.5, 12), (17.5, 12)])],
    'plus': [('line', [(6.5, 12), (17.5, 12)]), ('line', [(12, 6.5), (12, 17.5)])],
    'reload': [('arc', (12, 12), 7, -35, 270), ('arrowhead', (17.73, 7.98), 300, 4.2)],
    'chevron_right': [('line', [(9.5, 6), (15.5, 12), (9.5, 18)])],
    'chevron_left': [('line', [(14.5, 6), (8.5, 12), (14.5, 18)])],
    'chevron_down': [('line', [(6, 9.5), (12, 15.5), (18, 9.5)])],
    'info': [('circle', (12, 12), 8.5), ('line', [(12, 11), (12, 16.3)]), ('dot', (12, 7.9), 1.15)],
    'clock': [('circle', (12, 12), 8.5), ('line', [(12, 7.2), (12, 12), (15.4, 14)])],
    'arrow_up_right': [('line', [(7, 17), (16.5, 7.5)]), ('line', [(9, 7), (17, 7), (17, 15)])],
    'gear': [('circle', (12, 12), 3), ('gear', (12, 12), 8.2, 6.3)],
    'list': [('dot', (5.5, 7), 1.2), ('dot', (5.5, 12), 1.2), ('dot', (5.5, 17), 1.2),
             ('line', [(9, 7), (19.5, 7)]), ('line', [(9, 12), (19.5, 12)]), ('line', [(9, 17), (19.5, 17)])],
    'parcel': [('loop', [(4.5, 8.5), (12.5, 4.2), (19.5, 9.5), (17.5, 19.5), (7, 18.5)]),
               ('dot', (4.5, 8.5), 1.9), ('dot', (12.5, 4.2), 1.9), ('dot', (19.5, 9.5), 1.9),
               ('dot', (17.5, 19.5), 1.9), ('dot', (7, 18.5), 1.9)],
    'cpu': [('rrect', (6.5, 6.5), (17.5, 17.5), 2.2), ('rrect', (9.6, 9.6), (14.4, 14.4), 0.8),
            ('line', [(9.5, 3.5), (9.5, 6.5)]), ('line', [(14.5, 3.5), (14.5, 6.5)]),
            ('line', [(9.5, 17.5), (9.5, 20.5)]), ('line', [(14.5, 17.5), (14.5, 20.5)]),
            ('line', [(3.5, 9.5), (6.5, 9.5)]), ('line', [(3.5, 14.5), (6.5, 14.5)]),
            ('line', [(17.5, 9.5), (20.5, 9.5)]), ('line', [(17.5, 14.5), (20.5, 14.5)])],
    'scale': [('line', [(4, 15), (20, 15)]), ('line', [(4, 11.5), (4, 15)]), ('line', [(12, 12.5), (12, 15)]),
              ('line', [(20, 11.5), (20, 15)]), ('line', [(8, 13.5), (8, 15)]), ('line', [(16, 13.5), (16, 15)])],
    'point': [('circle', (12, 12), 6.5), ('dot', (12, 12), 1.8)],
}


class Painter:
    """按缩放比例绘制位图；返回 PIL RGBA 图像（屏幕像素）。"""

    def __init__(self, scale=1.0):
        self.scale = float(scale)

    def px(self, value):
        if not value:
            return 0
        return max(1, int(round(value * self.scale)))

    def fpx(self, value):
        return value * self.scale

    # ── 基础形状 ────────────────────────────────────────────────
    def _layer(self, width, height, draw_fn):
        """在 SS 倍画布上调用 draw_fn(draw, k)，再缩小到 width×height。"""
        big = Image.new('RGBA', (width * SS, height * SS), (0, 0, 0, 0))
        draw_fn(ImageDraw.Draw(big), SS)
        return big.resize((width, height), _LANCZOS)

    def panel(self, width, height, radius, fill, border=None, border_width=1.0, margin=0,
              shadow=None, ring=None, ring_width=0, opacity=1.0):
        """圆角面板。

        width/height 为可见形状尺寸，margin 为四周留白（用于阴影/焦点环）。
        fill/border/ring 为 (颜色, 不透明度) 或颜色字符串；shadow 为 (y偏移, 模糊, 不透明度)。
        """
        px = self.px
        m = px(margin)
        w, h = px(width), px(height)
        size = (w + 2 * m, h + 2 * m)
        r = min(self.fpx(radius), w / 2, h / 2)
        image = Image.new('RGBA', size, (0, 0, 0, 0))

        def color(value):
            if value is None:
                return None
            if isinstance(value, tuple):
                return rgba(*value)
            return rgba(value)

        if shadow:
            offset, blur, alpha = shadow
            oy = self.fpx(offset)

            def draw_shadow(draw, k):
                draw.rounded_rectangle([m * k, (m + oy) * k, (m + w) * k - 1, (m + h + oy) * k - 1],
                                       radius=r * k, fill=(0, 0, 0, round(255 * alpha)))
            layer = self._layer(*size, draw_shadow)
            if blur:
                layer = layer.filter(ImageFilter.GaussianBlur(self.fpx(blur) / 2))
            image = Image.alpha_composite(image, layer)
        if ring and ring_width:
            rw = self.fpx(ring_width)

            def draw_ring(draw, k):
                draw.rounded_rectangle([(m - rw) * k, (m - rw) * k, (m + w + rw) * k - 1, (m + h + rw) * k - 1],
                                       radius=(r + rw) * k, fill=color(ring))
            image = Image.alpha_composite(image, self._layer(*size, draw_ring))

        bw = self.fpx(border_width) if border else 0

        def draw_shape(draw, k):
            box = [m * k, m * k, (m + w) * k - 1, (m + h) * k - 1]
            if border:
                draw.rounded_rectangle(box, radius=r * k, fill=color(border))
                inner = [box[0] + bw * k, box[1] + bw * k, box[2] - bw * k, box[3] - bw * k]
                if fill is not None:
                    draw.rounded_rectangle(inner, radius=max(0, (r - bw)) * k, fill=color(fill))
                else:  # 只描边：挖空内部
                    draw.rounded_rectangle(inner, radius=max(0, (r - bw)) * k, fill=(0, 0, 0, 0))
            elif fill is not None:
                draw.rounded_rectangle(box, radius=r * k, fill=color(fill))
        shape = self._layer(*size, draw_shape)
        image = Image.alpha_composite(image, shape)
        return fade(image, opacity)

    def blank(self, width, height):
        return Image.new('RGBA', (max(1, self.px(width)), max(1, self.px(height))), (0, 0, 0, 0))

    def bottom_rule(self, width, height, fill, line):
        """表头：底部一条分隔线。"""
        w, h = max(2, self.px(width)), max(2, self.px(height))
        image = Image.new('RGBA', (w, h), rgba(fill))
        rule = max(1, self.px(1))
        ImageDraw.Draw(image).rectangle([0, h - rule, w, h], fill=rgba(line))
        return image

    def dot(self, diameter, color, box=None, x=None):
        """实心圆点；box=(宽,高) 时放在左侧留白处并垂直居中。"""
        d = self.fpx(diameter)
        bw, bh = (self.px(box[0]), self.px(box[1])) if box else (self.px(diameter) + 1, self.px(diameter) + 1)
        left = self.fpx(x) if x is not None else (bw - d) / 2
        top = (bh - d) / 2

        def draw_dot(draw, k):
            draw.ellipse([left * k, top * k, (left + d) * k - 1, (top + d) * k - 1], fill=rgba(color))
        return self._layer(bw, bh, draw_dot)

    def switch(self, on, hover=False, disabled=False, ring=False):
        w, h = T.SWITCH_SIZE
        if on:
            track = T.SWITCH_ON_HOVER if hover else T.SWITCH_ON
        else:
            track = T.SWITCH_OFF_HOVER if hover else T.SWITCH_OFF
        image = self.panel(w, h, h / 2, track, margin=T.FOCUS_MARGIN,
                           ring=(T.ACCENT, .42) if ring else None, ring_width=T.FOCUS_RING if ring else 0)
        m = self.px(T.FOCUS_MARGIN)
        pad = self.fpx(2)
        d = self.fpx(h) - 2 * pad
        left = m + (self.px(w) - pad - d if on else pad)
        top = m + pad
        size = image.size

        def draw_shadow(draw, k):
            draw.ellipse([left * k, (top + self.fpx(.8)) * k, (left + d) * k, (top + d + self.fpx(.8)) * k], fill=(0, 0, 0, 60))
        shadow = self._layer(*size, draw_shadow).filter(ImageFilter.GaussianBlur(self.fpx(1.2)))

        def draw_knob(draw, k):
            draw.ellipse([left * k, top * k, (left + d) * k, (top + d) * k], fill=(255, 255, 255, 255))
        image = Image.alpha_composite(image, shadow)
        image = Image.alpha_composite(image, self._layer(*size, draw_knob))
        return fade(image, .45 if disabled else 1)

    # ── 图标 ────────────────────────────────────────────────────
    def icon(self, name, color, size=16, stroke=1.75, opacity=1.0):
        spec = ICONS[name]
        s = self.px(size)
        unit = s / 24.0
        width = stroke * unit * (24.0 / max(16.0, size)) ** .35  # 小图标线条略粗，保证清晰
        paint = rgba(color, opacity)

        def draw_icon(draw, k):
            u = unit * k
            lw = max(1, width * k)

            def pt(p):
                return (p[0] * u, p[1] * u)

            def cap(p):
                x, y = pt(p)
                draw.ellipse([x - lw / 2, y - lw / 2, x + lw / 2, y + lw / 2], fill=paint)

            for item in spec:
                kind = item[0]
                if kind in ('line', 'loop'):
                    points = [pt(p) for p in item[1]]
                    if kind == 'loop':
                        points = points + [points[0], points[1]]
                    draw.line(points, fill=paint, width=round(lw), joint='curve')
                    if kind == 'line':
                        cap(item[1][0])
                        cap(item[1][-1])
                elif kind == 'circle':
                    (cx, cy), r = item[1], item[2]
                    draw.ellipse([(cx - r) * u - lw / 2, (cy - r) * u - lw / 2, (cx + r) * u + lw / 2, (cy + r) * u + lw / 2],
                                 outline=paint, width=round(lw))
                elif kind == 'knob':
                    (cx, cy), r = item[1], item[2]
                    draw.ellipse([(cx - r) * u - lw / 2, (cy - r) * u - lw / 2, (cx + r) * u + lw / 2, (cy + r) * u + lw / 2],
                                 fill=paint)
                elif kind == 'dot':
                    (cx, cy), r = item[1], item[2]
                    draw.ellipse([(cx - r) * u, (cy - r) * u, (cx + r) * u, (cy + r) * u], fill=paint)
                elif kind == 'fill':
                    draw.polygon([pt(p) for p in item[1]], fill=paint)
                    draw.line([pt(p) for p in item[1]] + [pt(item[1][0]), pt(item[1][1])], fill=paint,
                              width=round(lw * .9), joint='curve')
                elif kind in ('rrect', 'frect'):
                    (x0, y0), (x1, y1), r = item[1], item[2], item[3]
                    box = [x0 * u, y0 * u, x1 * u, y1 * u]
                    if kind == 'frect':
                        draw.rounded_rectangle(box, radius=r * u, fill=paint)
                    else:
                        draw.rounded_rectangle([box[0] - lw / 2, box[1] - lw / 2, box[2] + lw / 2, box[3] + lw / 2],
                                               radius=r * u + lw / 2, outline=paint, width=round(lw))
                elif kind == 'arc':
                    (cx, cy), r, start, end = item[1], item[2], item[3], item[4]
                    box = [(cx - r) * u - lw / 2, (cy - r) * u - lw / 2, (cx + r) * u + lw / 2, (cy + r) * u + lw / 2]
                    draw.arc(box, start, end, fill=paint, width=round(lw))
                    for angle in (start, end):
                        a = math.radians(angle)
                        cap((cx + r * math.cos(a), cy + r * math.sin(a)))
                elif kind == 'arrowhead':
                    (x, y), direction, length = item[1], item[2], item[3]
                    for side in (-1, 1):
                        a = math.radians(direction + 180 + side * 42)
                        tail = (x + length * math.cos(a), y + length * math.sin(a))
                        draw.line([pt((x, y)), pt(tail)], fill=paint, width=round(lw))
                        cap(tail)
                    cap((x, y))
                elif kind == 'gear':
                    (cx, cy), outer, inner = item[1], item[2], item[3]
                    points = []
                    for i in range(48):
                        a = math.radians(i * 7.5)
                        r = outer if (i // 3) % 2 == 0 else inner
                        points.append(pt((cx + r * math.cos(a), cy + r * math.sin(a))))
                    draw.line(points + points[:2], fill=paint, width=round(lw), joint='curve')
        return self._layer(s, s, draw_icon)

    def tile(self, name, color, size=28, glyph=17, radius=7.5):
        """系统设置风格的彩色图标方块。"""
        s = self.px(size)
        top = mix(color, '#FFFFFF', .14)

        def draw_tile(draw, k):
            for row in range(s * k):  # 竖向渐变
                t = row / max(1, s * k - 1)
                draw.line([(0, row), (s * k, row)], fill=rgba(mix(top, color, t)))
        gradient = self._layer(s, s, draw_tile)
        mask = Image.new('L', (s * SS, s * SS), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, s * SS - 1, s * SS - 1], radius=self.fpx(radius) * SS, fill=255)
        mask = mask.resize((s, s), _LANCZOS)
        image = Image.new('RGBA', (s, s), (0, 0, 0, 0))
        image.paste(gradient, (0, 0), mask)
        mark = self.icon(name, '#FFFFFF', glyph, stroke=1.9)
        offset = ((s - mark.width) // 2, (s - mark.height) // 2)
        image.alpha_composite(mark, offset)
        return image

    def app_icon(self, pixels):
        """应用图标（像素尺寸，不随缩放）：蓝色渐变圆角方块 + 宗地轮廓与界址点。"""
        s = pixels
        top, bottom = '#4BA3FF', '#0060DF'
        big = Image.new('RGBA', (s * SS, s * SS), (0, 0, 0, 0))
        draw = ImageDraw.Draw(big)
        for row in range(s * SS):
            draw.line([(0, row), (s * SS, row)], fill=rgba(mix(top, bottom, row / (s * SS - 1))))
        mask = Image.new('L', (s * SS, s * SS), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, s * SS - 1, s * SS - 1], radius=s * SS * .225, fill=255)
        base = Image.new('RGBA', (s * SS, s * SS), (0, 0, 0, 0))
        base.paste(big, (0, 0), mask)
        draw = ImageDraw.Draw(base)
        u = s * SS / 24.0
        poly = [(5.2, 9), (12.4, 5), (18.8, 9.8), (17, 18.8), (7.4, 18)]
        points = [(x * u, y * u) for x, y in poly]
        draw.polygon(points, fill=(255, 255, 255, 46))
        width = max(1, round(1.55 * u))
        draw.line(points + points[:2], fill=(255, 255, 255, 255), width=width, joint='curve')
        for x, y in points:
            r = 1.75 * u
            draw.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, 255))
            r2 = .8 * u
            draw.ellipse([x - r2, y - r2, x + r2, y + r2], fill=rgba(bottom))
        return base.resize((s, s), _LANCZOS)

    # ── 进度环 ──────────────────────────────────────────────────
    def ring(self, size, thickness, fraction, color, track=T.CONTROL, start=-90.0, sweep=None):
        """进度环；sweep 给定时画一段旋转弧（用于未知进度）。"""
        s = self.px(size)
        t = self.fpx(thickness)
        fraction = max(0.0, min(1.0, fraction))

        def draw_ring(draw, k):
            box = [t / 2 * k, t / 2 * k, (s - t / 2) * k, (s - t / 2) * k]
            inset = [box[0] - t / 2 * k, box[1] - t / 2 * k, box[2] + t / 2 * k, box[3] + t / 2 * k]
            draw.ellipse(inset, outline=rgba(track), width=round(t * k))
            if sweep is not None:
                a0, a1 = start, start + sweep
            elif fraction <= 0:
                return
            else:
                a0, a1 = start, start + 360 * fraction
            if a1 - a0 >= 359.9:
                draw.ellipse(inset, outline=rgba(color), width=round(t * k))
                return
            draw.arc(inset, a0, a1, fill=rgba(color), width=round(t * k))
            radius = (s - t) / 2
            for angle in (a0, a1):  # 圆头
                a = math.radians(angle)
                x = s / 2 + radius * math.cos(a)
                y = s / 2 + radius * math.sin(a)
                draw.ellipse([(x - t / 2) * k, (y - t / 2) * k, (x + t / 2) * k, (y + t / 2) * k], fill=rgba(color))
        return self._layer(s, s, draw_ring)

    def badge_circle(self, diameter, color, glyph=None, glyph_color='#FFFFFF'):
        """实心圆 + 可选图标（侧栏完成标记等）。"""
        s = self.px(diameter)

        def draw_circle(draw, k):
            draw.ellipse([0, 0, s * k - 1, s * k - 1], fill=rgba(color))
        image = self._layer(s, s, draw_circle)
        if glyph:
            mark = self.icon(glyph, glyph_color, diameter * .78, stroke=2.6)
            image.alpha_composite(mark, ((s - mark.width) // 2, (s - mark.height) // 2))
        return image

    def halo(self, diameter, color, glyph, glyph_color, glyph_size):
        """空状态插画：浅色圆底 + 图标。"""
        image = self.badge_circle(diameter, color)
        mark = self.icon(glyph, glyph_color, glyph_size, stroke=1.6)
        image.alpha_composite(mark, ((image.width - mark.width) // 2, (image.height - mark.height) // 2))
        return image

    def thumbnail(self, path, max_width, max_height, radius=8):
        """PNG 预览缩略图：等比缩放、圆角、细描边。失败时返回 None。"""
        try:
            with Image.open(path) as source:
                source = source.convert('RGBA')
                limit = (self.px(max_width), self.px(max_height))
                source.thumbnail(limit, _LANCZOS)
                picture = Image.new('RGBA', source.size, (255, 255, 255, 255))
                picture.alpha_composite(source)
        except Exception:
            return None
        w, h = picture.size
        mask = Image.new('L', (w * SS, h * SS), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, w * SS - 1, h * SS - 1], radius=self.fpx(radius) * SS, fill=255)
        mask = mask.resize((w, h), _LANCZOS)
        result = Image.new('RGBA', (w, h), (0, 0, 0, 0))
        result.paste(picture, (0, 0), mask)
        outline = Image.new('RGBA', (w * SS, h * SS), (0, 0, 0, 0))
        ImageDraw.Draw(outline).rounded_rectangle([0, 0, w * SS - 1, h * SS - 1], radius=self.fpx(radius) * SS,
                                                 outline=(0, 0, 0, 30), width=max(1, round(self.fpx(1) * SS)))
        result.alpha_composite(outline.resize((w, h), _LANCZOS))
        return result
