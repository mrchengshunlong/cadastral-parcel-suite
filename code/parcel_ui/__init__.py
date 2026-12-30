"""宗地图工具桌面界面：Tk/ttk 实现的浅色 Apple 风格窗口（侧栏导航 + 四步流程）。

    from parcel_ui import ParcelApp, enable_hidpi
    enable_hidpi()          # Windows：在创建 Tk 之前调用
    root = tk.Tk(); ParcelApp(root); root.mainloop()
"""
from .app import ParcelApp, launch
from .theme import enable_hidpi

__all__ = ['ParcelApp', 'enable_hidpi', 'launch']
