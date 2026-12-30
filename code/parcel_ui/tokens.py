"""设计令牌：偏白现代简洁风格的颜色、字体角色与尺寸。

界面其余代码只引用这里的名字；调整配色或字号时只改这一个文件。
尺寸均为逻辑像素（96 DPI 下的像素），运行时由 Theme.px() 按屏幕缩放。
"""

# ── 颜色（偏白极简浅色） ──────────────────────────────────────────
WINDOW = '#FFFFFF'          # 纯白主画布
SIDEBAR = '#F8FAFC'         # 极浅灰蓝侧栏
SURFACE = '#FFFFFF'         # 纯白卡片与表格
SURFACE_ALT = '#F9FAFB'     # 极淡斑马纹
SEPARATOR = '#E5E7EB'       # 卡片内细分隔线
BORDER = '#D1D5DB'          # 输入框描边
TEXT = '#111827'
TEXT_SECONDARY = '#4B5563'
TEXT_TERTIARY = '#9CA3AF'
ACCENT = '#2563EB'
ACCENT_HOVER = '#1D4ED8'
ACCENT_PRESSED = '#1E40AF'
ACCENT_DISABLED = '#93C5FD'
ACCENT_TINT = '#EFF6FF'
ROW_SELECTED = '#DBEAFE'
TEXT_SELECTED = '#BFDBFE'
CONTROL = '#F3F4F6'
CONTROL_HOVER = '#E5E7EB'
CONTROL_PRESSED = '#D1D5DB'
SIDEBAR_HOVER = '#EEF2F6'
SWITCH_ON = '#22C55E'
SWITCH_ON_HOVER = '#16A34A'
SWITCH_OFF = '#E5E7EB'
SWITCH_OFF_HOVER = '#D1D5DB'

SUCCESS = '#15803D'
SUCCESS_TINT = '#F0FDF4'
WARNING = '#B45309'
WARNING_TINT = '#FFFBEB'
DANGER = '#DC2626'
DANGER_TINT = '#FEF2F2'
MUTED = '#4B5563'
MUTED_TINT = '#F3F4F6'

# 语义色调：(文字/图标色, 浅底色)
TONES = {
    'accent': (ACCENT, ACCENT_TINT),
    'ok': (SUCCESS, SUCCESS_TINT),
    'warn': (WARNING, WARNING_TINT),
    'bad': (DANGER, DANGER_TINT),
    'muted': (MUTED, MUTED_TINT),
}

# 图标方块底色
TILES = {
    'blue': '#2563EB',
    'indigo': '#4F46E5',
    'teal': '#0D9488',
    'green': '#16A34A',
    'orange': '#EA580C',
    'purple': '#7C3AED',
    'gray': '#6B7280',
}

# ── 字体 ─────────────────────────────────────────────────────────
UI_FAMILIES = (
    'Microsoft YaHei UI', 'PingFang SC', 'Noto Sans CJK SC', 'Noto Sans SC',
    'Source Han Sans SC', 'Microsoft YaHei', 'Segoe UI', 'Helvetica', 'Arial',
)
NUMBER_FAMILIES = (
    'Segoe UI Variable Display', 'Segoe UI', 'SF Pro Display', 'Helvetica Neue',
    'Inter', 'Roboto', 'DejaVu Sans',
) + UI_FAMILIES

# 角色: (字号 pt, 粗细, 字体组)
TYPE = {
    'large_title': (19, 'bold', 'ui'),
    'title': (13, 'bold', 'ui'),
    'headline': (10, 'bold', 'ui'),
    'body': (10, 'normal', 'ui'),
    'body_bold': (10, 'bold', 'ui'),
    'secondary': (9, 'normal', 'ui'),
    'caption': (9, 'normal', 'ui'),
    'caption_bold': (9, 'bold', 'ui'),
    'section': (9, 'bold', 'ui'),
    'brand': (12, 'bold', 'ui'),
    'metric': (20, 'bold', 'number'),
    'ring': (17, 'bold', 'number'),
    'number': (10, 'normal', 'number'),
}

# ── 尺寸（逻辑像素） ──────────────────────────────────────────────
WINDOW_SIZE = (1180, 780)
MIN_SIZE = (980, 640)
SIDEBAR_WIDTH = 236
NAV_HEIGHT = 34
PAGE_PADDING = 28
CARD_RADIUS = 10
CARD_MARGIN = 4
CARD_PADDING = 16
CONTROL_RADIUS = 8
CONTROL_HEIGHT = 30
BUTTON_HEIGHT = 30
LARGE_BUTTON_HEIGHT = 38
FOCUS_MARGIN = 3
FOCUS_RING = 3
SWITCH_SIZE = (40, 24)
INSPECTOR_WIDTH = 264
