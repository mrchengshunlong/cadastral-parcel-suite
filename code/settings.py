"""Small, explicit drawing profile. Values are engineering defaults, not law."""
import json
import math
from pathlib import Path
from runtime_paths import resource_root

DEFAULT_PATH = resource_root() / "profiles/generic.json"
SEPARATOR_LINEWEIGHT=25
LEADER_LINEWEIGHT=13
SEPARATOR_HALF_MM=SEPARATOR_LINEWEIGHT/200


def _merge(base, updates, path="profile"):
    for key, value in updates.items():
        if key not in base:
            raise ValueError("Unknown setting: %s.%s" % (path, key))
        if isinstance(base[key], dict):
            if not isinstance(value, dict):
                raise ValueError("Expected object: %s.%s" % (path, key))
            _merge(base[key], value, path + "." + key)
        else:
            base[key] = value


def load_profile(path=None):
    base = json.loads(DEFAULT_PATH.read_text(encoding="utf-8-sig"))
    if path is not None and Path(path).resolve() != DEFAULT_PATH.resolve():
        _merge(base, json.loads(Path(path).read_text(encoding="utf-8-sig")))
    drawing = base["drawing"]
    if drawing['point_symbol_mode'] not in ('tiny_holes', 'parcel_uniform'):
        raise ValueError('Unknown point_symbol_mode')
    if drawing['owner_leader_style'] not in ('legacy', 'oblique'):
        raise ValueError('Unknown owner_leader_style')
    if drawing.get('owner_label_style', 'classic') not in ('classic', 'sector_centered'):
        raise ValueError('Unknown owner_label_style')
    if drawing.get('owner_dedup_mode', 'off') not in ('off', 'smart_cap'):
        raise ValueError('Unknown owner_dedup_mode')
    pb_lw = drawing.get('parcel_boundary_lineweight', 30)
    if isinstance(pb_lw, bool) or not isinstance(pb_lw, int) or pb_lw <= 0:
        raise ValueError('drawing.parcel_boundary_lineweight must be a positive integer')
    for key in ('point_position_step_mm', 'owner_group_radius_mm', 'minimum_separator_length_mm','owner_max_rotation_deg','inner_ambiguity_distance_mm'):
        value = drawing[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError('drawing.%s must be finite and nonnegative' % key)
    for key in ('parcel_min_point_diameter_mm', 'parcel_max_point_diameter_mm', 'owner_group_branch_mm','junction_minimum_point_text_mm'):
        value = drawing[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError('drawing.%s must be positive and finite' % key)
    if (drawing['parcel_min_point_diameter_mm'] > drawing['parcel_max_point_diameter_mm'] or
            drawing['owner_max_rotation_deg'] > 90):
        raise ValueError('Invalid parcel symbol range or owner rotation limit')
    for key in ('uniform_J_font', 'owner_interior_targets','allow_junction_font_exceptions'):
        if not isinstance(drawing[key], bool):
            raise ValueError('drawing.%s must be boolean' % key)
    cluster = base['controls']['corner_cluster_mm']
    if isinstance(cluster, bool) or not isinstance(cluster, (int, float)) or not math.isfinite(cluster) or cluster < 0:
        raise ValueError('corner_cluster_mm must be finite and nonnegative')
    if not isinstance(base['controls']['require_junction_points'], bool):
        raise ValueError('require_junction_points must be boolean')
    near_gap = drawing["point_label_no_leader_gap_mm"]
    if isinstance(near_gap, bool) or not isinstance(near_gap, (int, float)) or not math.isfinite(near_gap) or near_gap < 0:
        raise ValueError("point_label_no_leader_gap_mm must be finite and nonnegative")
    for key in ("neighbor_band_mm", "adjacency_tolerance_m", "point_diameter_mm", "point_text_mm",
                "owner_text_mm", "clearance_mm", "max_point_label_offset_mm", "max_owner_label_offset_mm",
                "template_base_scale", "minimum_text_mm", "minimum_point_text_mm", "owner_no_leader_gap_mm",
                "side_margin_mm", "complex_side_margin_mm", "vertical_margin_mm"):
        value = drawing[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError("drawing.%s must be positive and finite" % key)
    for key in ('tiny_hole_max_span_mm', 'tiny_hole_min_diameter_mm', 'tiny_hole_diameter_fraction'):
        value = drawing[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError('drawing.%s must be positive and finite' % key)
    if (drawing['tiny_hole_min_diameter_mm'] > drawing['point_diameter_mm'] or
            drawing['tiny_hole_diameter_fraction'] > 1):
        raise ValueError('Tiny-hole symbols cannot exceed the ordinary diameter or a unit size fraction')
    for key in ("paper_mm", "frame_mm"):
        if (not isinstance(drawing[key], list) or len(drawing[key]) != 2 or
                any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0
                    for x in drawing[key])):
            raise ValueError("drawing.%s must be a positive width/height pair" % key)
    if any(a + 30 > b for a, b in zip(drawing["frame_mm"], drawing["paper_mm"])):
        raise ValueError("Paper must leave space around frame for title and notes")
    scales = drawing["scales"]
    if (not isinstance(scales, list) or not scales or
            any(isinstance(s, bool) or not isinstance(s, (float, int)) or not math.isfinite(s) or s <= 0 for s in scales)
            or scales != sorted(set(scales))):
        raise ValueError("drawing.scales must be increasing unique positive numbers")
    if drawing["context_mode"] not in ("separators", "full"):
        raise ValueError("context_mode must be separators or full")
    if drawing["template"] is not None and not isinstance(drawing["template"], str):
        raise ValueError("drawing.template must be a path or null")
    for key in ("suppress_same_owner_dividers", "schematic_extensions", "show_neighbor_parcel_ids", "show_internal_owner", "repeat_four_sides", "main_callouts", "tiny_hole_symbols"):
        if not isinstance(drawing[key], bool):
            raise ValueError("drawing.%s must be boolean" % key)
    if not isinstance(base["controls"]["lock_neighbor_junctions"], bool):
        raise ValueError("controls.lock_neighbor_junctions must be boolean")
    chars = drawing["neighbor_text_max_chars"]
    if isinstance(chars, bool) or not isinstance(chars, int) or chars < 2:
        raise ValueError("neighbor_text_max_chars must be an integer >= 2")
    tolerance = base["controls"]["tolerance_m"]
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("controls.tolerance_m must be finite and nonnegative")
    paper_tolerance = base["controls"]["paper_tolerance_mm"]
    if isinstance(paper_tolerance, bool) or not isinstance(paper_tolerance, (float, int)) or not math.isfinite(paper_tolerance) or paper_tolerance < 0:
        raise ValueError("controls.paper_tolerance_mm must be finite and nonnegative")
    if base['controls']['start_policy'] not in ('northwest', 'northwest_junction'):
        raise ValueError('Unknown controls.start_policy')
    if not isinstance(base['controls']['preserve_significant_turns'], bool):
        raise ValueError('preserve_significant_turns must be boolean')
    angle = base['controls']['significant_turn_deg']
    if isinstance(angle, bool) or not isinstance(angle, (int, float)) or not math.isfinite(angle) or not 0 < angle < 180:
        raise ValueError('significant_turn_deg must be between 0 and 180')
    if not isinstance(base["controls"]["prefix"], str) or not base["controls"]["prefix"].strip():
        raise ValueError("A nonempty trial point prefix is required")
    if base["controls"]["inner_numbering_direction"] not in ("clockwise", "counterclockwise", "source"):
        raise ValueError("inner_numbering_direction must be clockwise, counterclockwise or source")
    if drawing["suppress_same_owner_dividers"] and not base["fields"]["owner_id"]:
        raise ValueError("Same-owner suppression requires an explicit owner_id field; names alone are insufficient")
    for key in ("parcel_id", "owner", "owner_id", "area", "village", "group"):
        if base["fields"][key] is not None and not isinstance(base["fields"][key], str):
            raise ValueError("Field names must be strings or null")
    return base


def field_value(feature, profile, key):
    field = profile["fields"][key]
    return feature["attributes"].get(field) if field else None


def owner_text(feature, profile):
    """Use explicitly supplied village/group columns; never invent names."""
    village = str(field_value(feature, profile, "village") or "").strip()
    group = str(field_value(feature, profile, "group") or "").strip()
    if village or group:
        return village + (group if not group.startswith(village) else group[len(village):])
    return str(field_value(feature, profile, "owner") or "").strip()


def boundary_owner_text(feature, profile):
    """User-requested display fallback; never writes inferred ownership to source."""
    value = owner_text(feature, profile)
    fallback = str((profile or {}).get("drawing", {}).get("uncovered_owner_label") or "国有土地").strip() or "国有土地"
    return fallback if value in ("", "国有", "国家", "国家所有") else value


def choose_target(features, parcel_id, profile):
    if parcel_id is not None:
        matches = [f for f in features if str(field_value(f, profile, "parcel_id") or "") == parcel_id]
    else:
        matches = [f for f in features if field_value(f, profile, "parcel_id")]
        if not matches and len(features) == 1:
            matches = list(features)
    if len(matches) != 1:
        raise ValueError("Use --parcel-id to identify exactly one target; check profile.fields.parcel_id")
    return matches[0]
