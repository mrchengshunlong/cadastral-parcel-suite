"""DWG 导出与纯净三件套交付模块：优先内置 ODAFileConverter 免 AutoCAD 离线批量转出 AutoCAD 2004 (AC1018) DWG，清理中间 DXF、隔离保底人工图、拒绝重号静默覆盖。"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import locale
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from runtime_paths import resource_root

DWG_2004_MAGIC = b"AC1018"
ALLOWED_PRE2008_MAGICS = (b"AC1012", b"AC1014", b"AC1015", b"AC1018")

DEFAULT_ODA_CANDIDATES = (
    r"C:\Program Files\ODA\ODAFileConverter 27.11.0\ODAFileConverter.exe",
    r"C:\Program Files\ODA\ODAFileConverter\ODAFileConverter.exe",
    r"C:\Program Files (x86)\ODA\ODAFileConverter\ODAFileConverter.exe",
)

DEFAULT_ACCORE_CANDIDATES = (
    r"C:\softwarepro\CAD2026\AutoCAD 2026\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2026\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2025\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2024\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2023\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2022\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2021\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2020\accoreconsole.exe",
    r"D:\Program Files\Autodesk\AutoCAD 2026\accoreconsole.exe",
    r"D:\Program Files\Autodesk\AutoCAD 2024\accoreconsole.exe",
    r"D:\Program Files\Autodesk\AutoCAD 2022\accoreconsole.exe",
)


def _hidden_subprocess_kwargs():
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
        si.wShowWindow = 0
        kwargs["startupinfo"] = si
    return kwargs


def _find_accore_from_registry():
    if os.name != "nt":
        return []
    found = []
    try:
        import winreg
    except ImportError:
        return found
    roots = (
        r"SOFTWARE\Autodesk\AutoCAD",
        r"SOFTWARE\WOW6432Node\Autodesk\AutoCAD",
    )
    for root_path in roots:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root_path) as key:
                i = 0
                while True:
                    try:
                        ver = winreg.EnumKey(key, i)
                        i += 1
                    except OSError:
                        break
                    with winreg.OpenKey(key, ver) as vkey:
                        j = 0
                        while True:
                            try:
                                lang = winreg.EnumKey(vkey, j)
                                j += 1
                            except OSError:
                                break
                            with winreg.OpenKey(vkey, lang) as lkey:
                                for val_name in ("AcadLocation", "Location"):
                                    try:
                                        loc, _ = winreg.QueryValueEx(lkey, val_name)
                                    except OSError:
                                        continue
                                    if loc:
                                        cand = Path(str(loc)) / "accoreconsole.exe"
                                        if cand.is_file():
                                            found.append(str(cand))
        except OSError:
            continue
    return found


def find_oda_converter(explicit=None):
    """查找随附或本机 ODAFileConverter.exe（免 AutoCAD 离线转 DWG 2004）。"""
    if explicit:
        ep = Path(str(explicit))
        if ep.is_file() and "oda" in ep.name.lower():
            return str(ep)
    bundled = resource_root() / "tools" / "oda" / "ODAFileConverter.exe"
    if bundled.is_file():
        return str(bundled)
    for cand in DEFAULT_ODA_CANDIDATES:
        if Path(cand).is_file():
            return cand
    oda_root = Path(r"C:\Program Files\ODA")
    if oda_root.is_dir():
        for exe in sorted(oda_root.glob("ODAFileConverter*/ODAFileConverter.exe"), reverse=True):
            if exe.is_file():
                return str(exe)
    return shutil.which("ODAFileConverter.exe")


def find_accoreconsole(explicit=None):
    """查找本机 AutoCAD accoreconsole.exe（优先显式路径 -> 注册表 -> 常见目录 -> PATH）。"""
    if explicit:
        ep = Path(str(explicit))
        if ep.is_file() and "oda" not in ep.name.lower():
            return str(ep)
    for cand in _find_accore_from_registry():
        if Path(cand).is_file():
            return cand
    for cand in DEFAULT_ACCORE_CANDIDATES:
        if Path(cand).is_file():
            return cand
    return shutil.which("accoreconsole.exe")


def find_dwg_converter(explicit=None):
    """返回可用的 (引擎类型, 可执行文件路径)：('oda'|'accore', path) 或 (None, None)。"""
    if explicit:
        ep = Path(str(explicit))
        if ep.is_file():
            return ("oda" if "oda" in ep.name.lower() else "accore"), str(ep)
    oda = find_oda_converter()
    if oda:
        return "oda", oda
    accore = find_accoreconsole()
    if accore:
        return "accore", accore
    return None, None


def read_dwg_magic(dwg_path):
    """读取 DWG 文件头前 6 字节版本号（如 AC1018 表示 AutoCAD 2004）。"""
    p = Path(dwg_path)
    if not p.is_file() or p.stat().st_size < 6:
        return b""
    with p.open("rb") as stream:
        return stream.read(6)


def is_pre2008_dwg(dwg_path):
    return read_dwg_magic(dwg_path) in ALLOWED_PRE2008_MAGICS


def _short_win_path(path_obj):
    """尽量返回 Windows 8.3 短路径，避免脚本中的空格或非 ASCII 路径被误解析。"""
    text = str(path_obj)
    if os.name != "nt":
        return text
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        res = ctypes.windll.kernel32.GetShortPathNameW(text, buf, len(buf))
        if res and res < len(buf) and buf.value:
            return buf.value
    except Exception:
        pass
    return text


def _safe_parcel_name(parcel_id):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(parcel_id or "")).strip(" .")[:80]


def convert_batch_dxf_to_dwg_oda(pairs, oda_exe=None, timeout=180):
    """使用内置 ODAFileConverter 批量将 DXF 离线转为 AutoCAD 2004 DWG (AC1018)。

    pairs: list[(src_dxf, dst_dwg)]
    返回 dict[Path(src_dxf)] = (ok: bool, msg: str)
    """
    exe = oda_exe or find_oda_converter()
    if not exe or not Path(exe).is_file():
        return {Path(s): (False, "未找到 ODAFileConverter.exe") for s, _ in pairs}
    results = {}
    if not pairs:
        return results
    with tempfile.TemporaryDirectory(prefix="oda2dwg_") as tmp:
        tmp_dir = Path(tmp)
        in_dir = tmp_dir / "in"
        out_dir = tmp_dir / "out"
        in_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        staged = []
        for idx, (src_dxf, dst_dwg) in enumerate(pairs):
            src_p, dst_p = Path(src_dxf), Path(dst_dwg)
            dst_p.parent.mkdir(parents=True, exist_ok=True)
            key = f"d_{idx:05d}"
            shutil.copy2(src_p, in_dir / f"{key}.dxf")
            staged.append((key, src_p, dst_p))

        proc = subprocess.run(
            [str(exe), str(in_dir), str(out_dir), "ACAD2004", "DWG", "0", "1", "*.dxf"],
            cwd=str(Path(exe).parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            **_hidden_subprocess_kwargs(),
        )
        for key, src_p, dst_p in staged:
            out_file = out_dir / f"{key}.dwg"
            if out_file.is_file() and out_file.stat().st_size > 0:
                magic = read_dwg_magic(out_file)
                if magic not in ALLOWED_PRE2008_MAGICS:
                    results[src_p] = (False, f"导出的 DWG 版本不符合 2008 以下要求（头部 {magic!r}）")
                else:
                    shutil.copy2(out_file, dst_p)
                    results[src_p] = (True, str(dst_p))
            else:
                results[src_p] = (False, f"ODAFileConverter 退出码 {proc.returncode}")
    return results


def convert_dxf_to_dwg(dxf_path, dwg_path, accoreconsole=None, timeout=60):
    """将单个 DXF 转为 AutoCAD 2004 DWG (AC1018)：优先内置 ODA，备选本机 AutoCAD。"""
    kind, exe = find_dwg_converter(accoreconsole)
    if not exe:
        return False, "未找到 ODAFileConverter.exe 或 AutoCAD accoreconsole.exe"
    dxf_path, dwg_path = Path(dxf_path), Path(dwg_path)
    if kind == "oda":
        res = convert_batch_dxf_to_dwg_oda([(dxf_path, dwg_path)], oda_exe=exe, timeout=timeout)
        return res[dxf_path]

    dwg_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dxf2dwg_") as tmp:
        tmp_dir = Path(tmp)
        in_dxf = tmp_dir / "in.dxf"
        out_dwg = tmp_dir / "out.dwg"
        scr = tmp_dir / "conv.scr"
        shutil.copy2(dxf_path, in_dxf)
        out_arg = _short_win_path(out_dwg)
        scr_enc = locale.getpreferredencoding(False) or "utf-8"
        scr.write_text(f'_SAVEAS\n2004\n"{out_arg}"\n_QUIT\n_Y\n', encoding=scr_enc, errors="strict")
        proc = subprocess.run(
            [exe, "/i", _short_win_path(in_dxf), "/s", _short_win_path(scr), "/l", "en-US"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            **_hidden_subprocess_kwargs(),
        )
        if out_dwg.is_file() and out_dwg.stat().st_size > 0:
            magic = read_dwg_magic(out_dwg)
            if magic not in ALLOWED_PRE2008_MAGICS:
                return False, f"导出的 DWG 版本不符合 2008 以下要求（头部 {magic!r}）"
            shutil.copy2(out_dwg, dwg_path)
            return True, str(dwg_path)
        return False, f"accoreconsole 退出码 {proc.returncode}"


def export_simple_package(
    output_dir,
    results,
    simple_dir=None,
    accoreconsole=None,
    max_workers=8,
    require_dwg=True,
    remove_dxf=True,
    converter=None,
):
    """将 DXF 转为 AutoCAD 2004 DWG 并原子构建纯净分户目录：

    - `ok` / `review` 且唯一宗地号、三件齐全：放入 `<simple_dir>/<ZDDM>/`（仅 `.dwg` + `.xlsx` + `地籍调查表.docx`）
    - `failed` 且 `draft_saved=True`：隔离放入 `<simple_dir>/待人工修改/<ZDDM>/`（绝不混入正式目录）
    - 重复宗地代码：拒绝静默覆盖并记入 `duplicate_conflicts`
    - 转换并校验后删除主输出目录中全部中间 `.dxf`，确保最终交付无 DXF 残留
    """
    output_dir = Path(output_dir)
    target_root = Path(simple_dir) if simple_dir else (output_dir.parent / (output_dir.name + "_简易版"))
    if converter is not None:
        engine_kind, exe = "custom", None
    else:
        engine_kind, exe = find_dwg_converter(accoreconsole)
        if require_dwg and not exe:
            raise RuntimeError(
                "未检测到内置 ODA 转换引擎或本机 AutoCAD（accoreconsole.exe），无法生成 AutoCAD 2004 DWG 文件。"
                "请检查 tools\\oda 目录完整性或在「出图选项 → 高级参数」中指定转换器路径。"
            )

    # 1. 事前重号检测（涵盖 ok / review / draft_saved）
    by_pid = {}
    for r in results:
        status = r.get("status")
        is_candidate = status in ("ok", "review") or bool(r.get("draft_saved"))
        if not is_candidate:
            continue
        pid = str(r.get("parcel_id") or "").strip()
        if not pid:
            continue
        by_pid.setdefault(pid, []).append(r)

    duplicate_conflicts = []
    duplicate_pids = set()
    for pid, items in sorted(by_pid.items()):
        if len(items) > 1:
            duplicate_pids.add(pid)
            duplicate_conflicts.append({
                "parcel_id": pid,
                "items": [
                    {
                        "source": str(it.get("source") or ""),
                        "oid": it.get("oid"),
                        "stem": it.get("stem"),
                        "status": it.get("status"),
                    }
                    for it in items
                ],
            })

    # 2. 收集所有需要转换的 DXF -> 主目录 <stem>.dwg
    conv_tasks = []
    for r in results:
        status = r.get("status")
        if status not in ("ok", "review") and not r.get("draft_saved"):
            continue
        stem = r.get("stem")
        pid = str(r.get("parcel_id") or "").strip()
        if not stem or not pid:
            continue
        src_dxf = output_dir / f"{stem}.dxf"
        dst_dwg_main = output_dir / f"{stem}.dwg"
        if src_dxf.is_file():
            conv_tasks.append((r, pid, src_dxf, dst_dwg_main))
        elif dst_dwg_main.is_file() and is_pre2008_dwg(dst_dwg_main):
            pass

    dwg_ok = 0
    dwg_failed = []

    if conv_tasks:
        if converter is None and engine_kind == "oda":
            batch_res = convert_batch_dxf_to_dwg_oda(
                [(src_dxf, dst_dwg) for _, _, src_dxf, dst_dwg in conv_tasks],
                oda_exe=exe,
            )
            for r, pid, src_dxf, dst_dwg in conv_tasks:
                ok, msg = batch_res.get(src_dxf, (False, "ODA 批量导出未返回结果"))
                if ok and dst_dwg.is_file() and is_pre2008_dwg(dst_dwg):
                    dwg_ok += 1
                    if remove_dxf and src_dxf.is_file():
                        src_dxf.unlink()
                else:
                    dwg_failed.append({"parcel_id": pid, "stem": r.get("stem"), "reason": msg or "DWG 转换或版本校验失败"})
        else:
            convert_fn = converter if converter is not None else (lambda s, d: convert_dxf_to_dwg(s, d, exe))
            workers = min(max(1, int(max_workers)), len(conv_tasks), max(2, (os.cpu_count() or 4) // 2))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(convert_fn, src_dxf, dst_dwg): (r, pid, src_dxf, dst_dwg)
                        for r, pid, src_dxf, dst_dwg in conv_tasks}
                for fut in as_completed(futs):
                    r, pid, src_dxf, dst_dwg = futs[fut]
                    try:
                        ok, msg = fut.result()
                    except Exception as exc:
                        ok, msg = False, str(exc)
                    if ok and dst_dwg.is_file() and is_pre2008_dwg(dst_dwg):
                        dwg_ok += 1
                        if remove_dxf and src_dxf.is_file():
                            src_dxf.unlink()
                    else:
                        dwg_failed.append({"parcel_id": pid, "stem": r.get("stem"), "reason": msg or "DWG 转换或版本校验失败"})

    # 清理主目录缓存中的临时 DXF
    if remove_dxf:
        for extra_dxf in list(output_dir.glob("*.dxf")):
            stem = extra_dxf.stem
            if (output_dir / f"{stem}.dwg").is_file() and is_pre2008_dwg(output_dir / f"{stem}.dwg"):
                extra_dxf.unlink()

    # 3. 原子构建纯净三件套分户目录 + 待人工修改隔离目录
    staging_root = target_root.parent / (target_root.name + ".__staging__")
    if staging_root.exists():
        shutil.rmtree(staging_root)
    staging_root.mkdir(parents=True, exist_ok=True)

    delivered_formal = []
    isolated_manual = []
    missing_files = []

    for r in results:
        status = r.get("status")
        is_formal = status in ("ok", "review")
        is_manual = (not is_formal) and bool(r.get("draft_saved"))
        if not (is_formal or is_manual):
            continue
        stem = r.get("stem")
        pid = str(r.get("parcel_id") or "").strip()
        if not stem or not pid or pid in duplicate_pids:
            continue

        src_dwg = output_dir / f"{stem}.dwg"
        src_xlsx = output_dir / f"{stem}.界址点成果表.xlsx"
        src_docx = output_dir / f"{stem}.地籍调查表.docx"
        src_pdf = output_dir / f"{stem}.pdf"
        src_note = output_dir / f"{stem}.问题说明.txt"

        missing = []
        if not src_dwg.is_file() or not is_pre2008_dwg(src_dwg):
            missing.append(".dwg(AC1018)")
        if not src_xlsx.is_file():
            missing.append(".xlsx")
        if not src_docx.is_file():
            missing.append(".docx")

        if missing:
            missing_files.append({"parcel_id": pid, "stem": stem, "status": status, "missing": missing})
            continue

        safe_pid = _safe_parcel_name(pid) or _safe_parcel_name(stem)
        if is_formal:
            sub = staging_root / safe_pid
            sub.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_dwg, sub / f"{safe_pid}.dwg")
            shutil.copy2(src_xlsx, sub / f"{safe_pid}.xlsx")
            shutil.copy2(src_docx, sub / f"{safe_pid}地籍调查表.docx")
            if src_pdf.is_file():
                shutil.copy2(src_pdf, sub / f"{safe_pid}.pdf")
            delivered_formal.append(pid)
        else:
            sub = staging_root / "待人工修改" / safe_pid
            sub.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_dwg, sub / f"{safe_pid}.dwg")
            shutil.copy2(src_xlsx, sub / f"{safe_pid}.xlsx")
            shutil.copy2(src_docx, sub / f"{safe_pid}地籍调查表.docx")
            if src_pdf.is_file():
                shutil.copy2(src_pdf, sub / f"{safe_pid}.pdf")
            if src_note.is_file():
                shutil.copy2(src_note, sub / f"{safe_pid}.问题说明.txt")
            isolated_manual.append(pid)

    if target_root.exists():
        shutil.rmtree(target_root)
    os.replace(staging_root, target_root)

    remaining_dxf_main = len(list(output_dir.glob("*.dxf")))
    remaining_dxf_simple = len(list(target_root.rglob("*.dxf")))
    remaining_dxf_count = remaining_dxf_main + remaining_dxf_simple

    formal_expected = sum(
        1 for r in results if r.get("status") in ("ok", "review")
    )
    passed = (
        not duplicate_conflicts
        and not dwg_failed
        and not missing_files
        and remaining_dxf_count == 0
        and len(delivered_formal) == formal_expected
    )

    return {
        "simple_dir": str(target_root),
        "dwg_version": "AC1018 (AutoCAD 2004)",
        "dwg_engine": engine_kind,
        "parcels": len(delivered_formal),
        "requested_formal": formal_expected,
        "delivered_formal": len(delivered_formal),
        "isolated_manual": len(isolated_manual),
        "isolated_manual_ids": isolated_manual,
        "dwg_converted": dwg_ok,
        "dwg_failed": dwg_failed,
        "dxf_fallback": 0,
        "duplicate_conflicts": duplicate_conflicts,
        "missing_files": missing_files,
        "remaining_dxf_count": remaining_dxf_count,
        "passed": passed,
        "accoreconsole": exe,
    }


# 兼容保留旧符号名
publish_dwg_deliverables = export_simple_package
