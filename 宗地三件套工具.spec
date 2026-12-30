# Portable folder: avoids extracting a full runtime again for every process.
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

root = Path(SPECPATH)
pyproj_datas = collect_data_files('pyproj')
pkg_metadata = [
    *copy_metadata('rustpy-xlsxwriter'),
    *copy_metadata('python-calamine'),
]

a = Analysis(
    [str(root / 'code/parcel_app.py')],
    pathex=[str(root / 'code')],
    binaries=[(str(root / 'code/parcel_fast.pyd'), '.')],
    datas=[
        (str(root / 'data/模板.dxf'), 'data'),
        (str(root / 'data/地籍调查表模板.docx'), 'data'),
        (str(root / 'profiles'), 'profiles'),
        (str(root / 'tools/oda'), 'tools/oda'),
        *pyproj_datas,
        *pkg_metadata,
    ],
    hiddenimports=[
        'ezdxf.addons.drawing.matplotlib',
        'ezdxf.npshapes',
        'matplotlib.backends.backend_pdf',
        'xlsxwriter',
        'jzd_xlsx',
        'docx',
        'djdcb_docx',
        'qjdcb_standard_docx',
        'qa_audit',
        'sector_layout',
        'parcel_overrides',
        'sep_neighbor_harmony',
        'separator_azimuth',
        'source_adapter',
        'topology_clean',
        'thinning_strategies',
        'export_extras',
        'simple_export',
        'rust_accel',
        'parcel_fast',
        'python_calamine',
        'rustpy_xlsxwriter',
        'fitz',
        'shapefile',
        'parcel_ui.presets',
    ],
    hookspath=[],
    hooksconfig={'matplotlib': {'backends': ['Agg', 'pdf']}},
    runtime_hooks=[],
    excludes=[
        'arcpy', 'qgis', 'geopandas', 'pandas', 'scipy', 'sympy', 'pytest',
        'PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'IPython', 'jupyter',
        'numpy.f2py', 'numpy.testing', 'matplotlib.tests',
        'PIL.ImageQt', 'tkinter.test', 'test',
    ],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='宗地三件套工具',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='宗地三件套工具',
)
