"""Bounded thumbnail selection for the offline visualization API."""

DENSITIES = (48, 96, 192, 320)
DEFAULT_DENSITY = 192


def visual_density(value):
    try:
        value = int(value)
    except (ValueError, TypeError):
        return DEFAULT_DENSITY

    return value if value in DENSITIES else DEFAULT_DENSITY


def visual_sample(entries, limit):
    """Stable, evenly distributed sample for copy animations."""

    count = min(len(entries), visual_density(limit))

    if not count:
        return []

    return [
        entries[i * len(entries) // count]
        for i in range(count)
    ]


def preview_window(entries, limit, offset=0):
    """Rolling preview window that eventually visits every entry."""

    total = len(entries)
    count = min(total, visual_density(limit))

    if not count:
        return [], 0

    if count == total:
        return entries, 0

    offset = max(0, int(offset)) % total

    sample = [
        entries[(offset + i) % total]
        for i in range(count)
    ]

    next_offset = (offset + min(24, count)) % total

    return sample, next_offset
