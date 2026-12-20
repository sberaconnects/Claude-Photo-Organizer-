"""Offline photo metadata and efficient sidecar discovery."""

import math
import os
import re
from bisect import bisect_left
from functools import lru_cache


@lru_cache(maxsize=64)
def json_files(directory):
    return tuple(sorted(
        name for name in os.listdir(directory)
        if name.lower().endswith(".json")
    ))


def find_sidecar(path):
    directory, name = os.path.split(path)
    directory = directory or "."

    def usable(filename):
        candidate = os.path.join(directory, filename)

        if os.path.isfile(candidate) and not os.path.islink(candidate):
            return candidate

        return None

    for suffix in (".json", ".supplemental-metadata.json"):
        candidate = usable(name + suffix)

        if candidate:
            return candidate

    match = re.match(r"(.*?)(\(\d+\))(\.\w+)$", name)
    prefix = match.group(1) + match.group(3) if match else name + "."

    names = json_files(directory)
    index = bisect_left(names, prefix)

    while index < len(names):
        filename = names[index]

        if not filename.startswith(prefix):
            break

        if match:
            valid = filename.endswith(match.group(2) + ".json")
        else:
            valid = not re.search(r"\(\d+\)\.json$", filename)

        if valid:
            candidate = usable(filename)

            if candidate:
                return candidate

        index += 1

    return None


def valid_coordinates(latitude, longitude):
    try:
        lat = float(latitude)
        lon = float(longitude)

        if not math.isfinite(lat) or not math.isfinite(lon):
            return None

        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None

        # Common placeholder for unavailable GPS information.
        if lat == 0 and lon == 0:
            return None

        return [round(lat, 6), round(lon, 6)]

    except (ValueError, TypeError, OverflowError):
        return None


def dms_to_decimal(values, reference, allowed):
    if isinstance(reference, bytes):
        reference = reference.decode("ascii")

    reference = str(reference).strip().upper()

    if reference not in allowed:
        raise ValueError("Invalid GPS reference")

    degrees, minutes, seconds = map(float, values)

    if degrees < 0 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
        raise ValueError("Invalid GPS coordinates")

    result = degrees + minutes / 60 + seconds / 3600

    return -result if reference in ("S", "W") else result


def gps_from_exif(exif):
    try:
        gps = exif.get_ifd(34853)

        return valid_coordinates(
            dms_to_decimal(gps[2], gps[1], ("N", "S")),
            dms_to_decimal(gps[4], gps[3], ("E", "W"))
        )

    except Exception:
        return None


def takeout_gps(metadata):
    for key in ("geoDataExif", "geoData"):
        geo = metadata.get(key)

        if not isinstance(geo, dict):
            continue

        coordinates = valid_coordinates(
            geo.get("latitude"),
            geo.get("longitude")
        )

        if coordinates:
            return coordinates

    return None
