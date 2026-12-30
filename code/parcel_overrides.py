"""Per-parcel micro-tuning overrides for difficult separator wedges (keyed by ZDDM).

All overrides still pass through ``neighbors.clear_display`` and ``batch_engine._audit``
hard geometry/collision checks; an override only guides the preferred target azimuth
and/or prefers shorter clean straight stubs without ever bypassing hard rules.
"""
import math


SEPARATOR_OVERRIDES = {}


def overrides_for_parcel(parcel_id):
    """Return list of separator override specs for the given ZDDM, or empty list."""
    if not parcel_id:
        return []
    return list(SEPARATOR_OVERRIDES.get(str(parcel_id).strip(), ()))


def match_separator_override(record, preferred_angle_rad, overrides):
    """Return matching override dict for a transition record, or None."""
    if not overrides:
        return None
    rec_oids = set(record.get("neighbor_oids") or ())
    pref_deg = math.degrees(preferred_angle_rad)
    for spec in overrides:
        if rec_oids != set(spec.get("oids") or ()):
            continue
        rng = spec.get("near_angle_range")
        if rng is not None:
            lo, hi = rng
            # Normalize to [-180, 180]
            deg = (pref_deg + 180.0) % 360.0 - 180.0
            if not (lo <= deg <= hi):
                continue
        return spec
    return None
