"""Wrap Chinese boundary names at administrative-name boundaries.

Long proper-name tokens stay whole even if they exceed the requested row width;
the drawing layout can widen, move, or reduce the font instead of cutting a name.
"""
import re


_NAMES = re.compile(r".+?(?:特别行政区|自治区|自治州|村民委员会|居民委员会|股份经济合作社|经济合作社|村民小组|农民集体|国有土地|街道|社区|行政村|林场|农场|省|市|区|县|镇|乡|村|组)|.+$", re.DOTALL)


def display_owner_identity(value):
    """Match an explicit group name with/without its collective suffix.

    This is a display comparison only. It must not merge source parcels,
    remove contact changes, or replace the original owner annotation.
    """
    value=str(value or '').strip()
    if value.endswith('农民集体'):
        stem=value[:-4]
        if stem.endswith(('村民小组','农业生产合作社','经济合作社')):return stem
    return value


def wrap_owner_name(value, max_chars):
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    lines = []
    for paragraph in str(value).splitlines():
        tokens = [match.group() for match in _NAMES.finditer(paragraph) if match.group()]
        current = ""
        for token in tokens:
            if current and len(current) + len(token) > max_chars:
                lines.append(current)
                current = ""
            current += token
        if current:
            lines.append(current)
    return lines or [str(value)]
