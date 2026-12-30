"""内置模块化方案预设（Profile Presets）：一键切换极简通用与复杂异形/国标增强配置。"""
from __future__ import annotations

from dataclasses import replace

PRESET_CHOICES = (
    ("generic", "标准通用（默认）"),
    ("complex_enhanced", "复杂异形宗地增强"),
    ("standard_national", "国标纯代码无模板"),
)

PRESET_DESCRIPTIONS = {
    "generic": "保持 V2 极简默认行为：模板填充、固定纸面容差抽稀、经典贴边标注、标准三件套。",
    "complex_enhanced": (
        "面向弯曲/深凹/多村组异形宗地：开启邻宗拓扑清洗、自适应点数抽稀、扇区视觉居中摆正、"
        "同名防刷屏去重、外法向视觉四至、加粗红线、J1 签章闭环、国标纯代码调查表（含内图廓草图与附表）及 A3 矢量 PDF。"
    ),
    "standard_national": (
        "零外部 Word 模板依赖：启用国标纯代码调查表、J1 签章闭环、扇区居中摆正、同名去重及 A4 矢量 PDF。"
    ),
}

# 每个预设覆写的策略字段（绝不覆写用户已选的路径、字段映射与个人签名）
PRESET_OVERRIDES = {
    "generic": {
        "preset": "generic",
        "topology_clean_mode": "off",
        "thinning_mode": "fixed",
        "scale_margin_factor": "1.0",
        "point_label_density_mode": "all",
        "owner_label_style": "classic",
        "owner_dedup_mode": "off",
        "four_sides_mode": "robust",
        "parcel_boundary_lineweight": "30",
        "area_mode": "geometry",
        "jzd_show_building_footprint": False,
        "djdcb_engine": "template",
        "djdcb_anchor_j1": False,
        "djdcb_todo_mode": "blank",
        "djdcb_include_sketch_map": False,
        "djdcb_include_jzd_appendix": False,
        "export_vector_pdf": "off",
        "export_inner_png": False,
        "export_pdf_bundle": False,
        "export_summary_xlsx": False,
    },
    "complex_enhanced": {
        "preset": "complex_enhanced",
        "topology_clean_mode": "standard",
        "thinning_mode": "adaptive",
        "adaptive_max_pts": "100",
        "adaptive_max_area_err_pct": "1.5",
        "scale_margin_factor": "1.25",
        "point_label_density_mode": "thin_dense",
        "dense_j_min_dist_mm": "4.6",
        "owner_label_style": "sector_centered",
        "owner_dedup_mode": "smart_cap",
        "four_sides_mode": "visual_normal",
        "parcel_boundary_lineweight": "50",
        "area_mode": "geometry",
        "jzd_show_building_footprint": True,
        "djdcb_engine": "standard",
        "djdcb_anchor_j1": True,
        "djdcb_todo_mode": "blank",
        "djdcb_include_sketch_map": True,
        "djdcb_sketch_map_mode": "inner_frame",
        "djdcb_include_jzd_appendix": True,
        "export_vector_pdf": "A3",
        "export_inner_png": True,
        "export_pdf_bundle": True,
        "export_summary_xlsx": True,
    },
    "standard_national": {
        "preset": "standard_national",
        "topology_clean_mode": "standard",
        "thinning_mode": "fixed",
        "scale_margin_factor": "1.0",
        "point_label_density_mode": "all",
        "owner_label_style": "sector_centered",
        "owner_dedup_mode": "smart_cap",
        "four_sides_mode": "robust",
        "parcel_boundary_lineweight": "30",
        "area_mode": "geometry",
        "jzd_show_building_footprint": False,
        "djdcb_engine": "standard",
        "djdcb_anchor_j1": True,
        "djdcb_todo_mode": "blank",
        "djdcb_include_sketch_map": False,
        "djdcb_include_jzd_appendix": False,
        "export_vector_pdf": "A4",
        "export_inner_png": False,
        "export_pdf_bundle": False,
        "export_summary_xlsx": True,
    },
}


def apply_preset_to_form(form, preset_id: str):
    """将指定预设的策略参数应用到 JobForm，保留用户的路径、字段与个人落款。"""
    key = preset_id if preset_id in PRESET_OVERRIDES else "generic"
    return replace(form, **PRESET_OVERRIDES[key])


def active_module_badges(form) -> list[str]:
    """返回当前已启用的非默认模块化功能简短摘要列表，用于界面状态提示。"""
    badges = []
    if getattr(form, "topology_clean_mode", "off") == "standard":
        badges.append("邻宗拓扑清洗")
    elif getattr(form, "topology_clean_mode", "off") == "standard_with_fallback":
        badges.append("拓扑清洗+兜底补漏")
    if getattr(form, "thinning_mode", "fixed") == "adaptive":
        badges.append("自适应抽稀")
    elif getattr(form, "thinning_mode", "fixed") == "none":
        badges.append("全顶点不抽稀")
    if str(getattr(form, "j1_anchor_source", "") or "").strip():
        badges.append("外部J1起点")
    if getattr(form, "point_label_density_mode", "all") == "thin_dense":
        badges.append("过密留圈隐号")
    if getattr(form, "owner_label_style", "classic") == "sector_centered":
        badges.append("扇区摆正")
    if getattr(form, "owner_dedup_mode", "off") == "smart_cap":
        badges.append("同名去重")
    if getattr(form, "four_sides_mode", "robust") == "visual_normal":
        badges.append("视觉外法向四至")
    if str(getattr(form, "parcel_boundary_lineweight", "30")) == "50":
        badges.append("加粗红线")
    if getattr(form, "djdcb_engine", "template") == "standard":
        badges.append("国标纯代码调查表")
    if getattr(form, "djdcb_anchor_j1", False):
        badges.append("J1签章闭环")
    pdf_mode = str(getattr(form, "export_vector_pdf", "off")).upper()
    if pdf_mode in ("A4", "A3"):
        badges.append(f"{pdf_mode}矢量PDF")
    if getattr(form, "export_pdf_bundle", False):
        badges.append("打印合集")
    if getattr(form, "export_summary_xlsx", False):
        badges.append("汇总核对表")
    return badges
