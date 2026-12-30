"""扩展交付输出模块：批量书签打印合集 PDF 与 rustpy-xlsxwriter 批次汇总核对表。"""
from __future__ import annotations

from pathlib import Path


def build_pdf_print_bundle(pdf_entries: list[tuple[str, Path]], out_pdf_path: Path) -> dict:
    """将全部宗地矢量 PDF 按顺序合并为单份带书签的打印合集 PDF。

    pdf_entries: list[(bookmark_title, pdf_path)]
    """
    import fitz

    out_pdf = Path(out_pdf_path)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    merged = fitz.open()
    toc = []
    included = 0
    for title, pdf_path in pdf_entries:
        p = Path(pdf_path)
        if not p.is_file():
            continue
        src = fitz.open(str(p))
        try:
            if len(src) == 0:
                continue
            start_page = len(merged) + 1  # 1-based TOC page number
            merged.insert_pdf(src)
            toc.append([1, str(title), start_page])
            included += 1
        finally:
            src.close()
    if toc:
        merged.set_toc(toc)
    total_pages = len(merged)
    if total_pages > 0:
        merged.save(str(out_pdf), deflate=True)
    merged.close()
    return {
        "path": str(out_pdf) if total_pages > 0 else "",
        "parcels": included,
        "pages": total_pages,
        "bookmarks": len(toc),
    }


def write_batch_summary_xlsx(rows: list[dict], out_xlsx_path: Path) -> dict:
    """使用 rustpy-xlsxwriter (FastExcel) 高速写出批次汇总核对表 .xlsx。"""
    from rustpy_xlsxwriter import FastExcel

    out_path = Path(out_xlsx_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data = list(rows or [])
    if not data:
        data = [{"序号": "", "宗地代码": "", "状态": "无记录"}]
    FastExcel(str(out_path)).sheet("批次汇总核对表", data).save()
    return {
        "path": str(out_path),
        "rows": len(rows or []),
    }
