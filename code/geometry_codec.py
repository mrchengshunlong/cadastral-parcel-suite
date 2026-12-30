"""Restore geometry values from saved layout inputs without loading batch tools."""
from shapely.geometry import shape


def restore_geometry(value):
    if isinstance(value,dict) and 'type' in value and ('coordinates' in value or 'geometries' in value):
        return shape(value)
    return value
