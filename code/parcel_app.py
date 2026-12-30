"""Desktop/CLI entry point. Freeze support must precede GUI and GIS imports."""
import argparse
import json
import os
from pathlib import Path
import sys
import traceback


def _configure_portable_env():
    """Ensure matplotlib/ezdxf caches and pyproj data resolve cleanly on any Windows PC."""
    from runtime_paths import cache_root, resource_root
    croot = cache_root()
    try:
        croot.mkdir(parents=True, exist_ok=True)
    except OSError:
        import tempfile
        croot = Path(tempfile.gettempdir()) / '宗地三件套工具_cache'
        croot.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault('XDG_CACHE_HOME', str(croot))
    os.environ.setdefault('MPLCONFIGDIR', str(croot / 'matplotlib'))
    os.environ.setdefault('EZDXF_CACHE_DIR', str(croot / 'ezdxf'))
    if getattr(sys, 'frozen', False):
        proj_cand = resource_root() / 'pyproj' / 'proj_dir' / 'share' / 'proj'
        if proj_cand.is_dir():
            os.environ.setdefault('PROJ_DATA', str(proj_cand))
            os.environ.setdefault('PROJ_LIB', str(proj_cand))


def main():
    for name in ('stdout','stderr'):
        if getattr(sys,name) is None:setattr(sys,name,open(os.devnull,'w',encoding='utf-8'))
    _configure_portable_env()
    parser=argparse.ArgumentParser(description='宗地三件套工具（宗地图 DWG + 界址点成果表 + 地籍调查表）')
    parser.add_argument('--job',type=Path,help='运行保存的批次JSON设置，不显示界面')
    parser.add_argument('--report',type=Path,help='命令行运行结果JSON')
    parser.add_argument('--self-check',type=Path,help='核对冻结依赖、模板和输入界面后写入JSON')
    args=parser.parse_args()
    try:
        if args.self_check:
            import ezdxf,numpy,shapely,pyproj,matplotlib,PIL,python_calamine,shapefile,xlsxwriter,docx
            from parcel_ui import ParcelApp,enable_hidpi
            from runtime_paths import resource_root
            from template_dxf import template_spec
            enable_hidpi()
            import tkinter as tk
            root=tk.Tk();root.withdraw();app=ParcelApp(root)
            root.geometry('%dx%d+20000+20000'%app.default_size);root.deiconify();root.update()
            # 新界面分为四个步骤页：逐页切换并滚动到关键控件，检查其完整显示在默认窗口内。
            layout=app.layout_report()
            ui_fits=layout['fits']
            from simple_export import find_dwg_converter
            dwg_kind, dwg_exe = find_dwg_converter()
            try:
                import parcel_fast as _pf
                rust_ok = True
            except Exception:
                rust_ok = False
            result={'frozen':getattr(sys,'frozen',False),'python':sys.version,'ezdxf':ezdxf.__version__,
                'numpy':numpy.__version__,'shapely':shapely.__version__,'pyproj':pyproj.__version__,
                'matplotlib':matplotlib.__version__,'Pillow':PIL.__version__,
                'dwg_engine':dwg_kind,'dwg_converter':dwg_exe,'parcel_fast':rust_ok,
                'template':template_spec(resource_root()/'data/模板.dxf')['window_mm'],
                'UI_fields':list(app.field_vars),'UI_source_picker':True,'UI_worker_control':True,
                'UI_minimum_size':list(root.minsize()),'UI_controls_fit_default_window':ui_fits,
                'UI_table_height':layout['table_height'],'UI_pages':layout['pages'],
                'UI_scale':layout['scale'],'UI_default_size':layout['default_size']}
            if not ui_fits:raise RuntimeError('输入界面控件超出默认窗口。')
            app.destroy();args.self_check.parent.mkdir(parents=True,exist_ok=True)
            args.self_check.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
            return 0
        if args.job:
            from batch_engine import recommended_workers,run_batch
            config=json.loads(args.job.read_text(encoding='utf-8-sig'))
            if 'workers' in config and config['workers'] is not None:
                config['workers']=max(1,min(int(config['workers']),recommended_workers()))
            result=run_batch(config,lambda value:print(json.dumps(value,ensure_ascii=True),flush=True))
            if args.report:
                args.report.parent.mkdir(parents=True,exist_ok=True)
                args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
            summary=result.get('summary') or {}
            delivery=summary.get('delivery_audit') or summary.get('simple_export') or {}
            if summary.get('failed') or (delivery and not delivery.get('passed',True)):
                return 2
            return 0
        from parcel_ui import ParcelApp,enable_hidpi
        enable_hidpi()  # Windows 高分屏：须在创建 Tk 之前声明 DPI 感知
        import tkinter as tk
        root=tk.Tk();ParcelApp(root);root.mainloop();return 0
    except Exception as error:
        detail={'error':str(error),'traceback':traceback.format_exc()}
        if args.report:
            args.report.parent.mkdir(parents=True,exist_ok=True)
            args.report.write_text(json.dumps(detail,ensure_ascii=False,indent=2),encoding='utf-8')
        elif args.self_check:args.self_check.write_text(json.dumps(detail,ensure_ascii=False,indent=2),encoding='utf-8')
        else:
            from tkinter import messagebox
            messagebox.showerror('宗地图工具',str(error))
        traceback.print_exc();return 1


if __name__=='__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
