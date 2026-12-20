"""Offline, deterministic photo organization rules."""

import re
from datetime import datetime, timezone
from pathlib import Path


def capture_date(record):
    """Return a capture date and its source."""

    embedded = record.get("capture_date")

    if embedded:
        try:
            return (
                datetime.fromisoformat(
                    str(embedded).replace("Z", "+00:00")
                ).date(),
                "metadata",
            )
        except (ValueError, TypeError):
            pass

        for fmt in (
            "%Y:%m:%d %H:%M:%S",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
        ):
            try:
                return datetime.strptime(embedded, fmt).date(), "metadata"
            except (ValueError, TypeError):
                continue

    taken = record.get("taken")

    if taken:
        try:
            return (
                datetime.fromtimestamp(
                    int(taken), tz=timezone.utc
                ).date(),
                "sidecar",
            )
        except (ValueError, TypeError, OverflowError, OSError):
            pass

    filename = record.get("name", "")

    match = re.search(
        r"(?<!\d)((?:19|20)\d{2})[-_]?(\d{2})[-_]?(\d{2})(?!\d)",
        filename,
    )

    if match:
        try:
            return (
                datetime(*map(int, match.groups())).date(),
                "filename",
            )
        except ValueError:
            pass

    return None, "unknown"


def destination_folder(record):
    """Return a relative destination folder."""

    if record.get("error"):
        return "_Review/Unreadable"

    name = record.get("name", "")
    kind = record.get("kind", "photo")

    if kind == "video":
        category = "Videos"
    elif re.search(r"screen[-_ ]?shot", name, re.I):
        category = "Screenshots"
    else:
        category = "Photos"

    date, _ = capture_date(record)

    if date is None:
        return f"_Review/UnknownDate/{category}"

    return f"{category}/{date.year}/{date.month:02d}"


def location_destination_folder(record, places):
    """Organize media using approximate offline place recognition."""

    original = destination_folder(record)

    # Preserve the existing unreadable and screenshot rules.
    if record.get("error"):
        return original

    if (
        original.startswith("Screenshots/")
        or original.endswith("/Screenshots")
    ):
        return original

    # Preserve media type even when the capture date is unknown.
    if original.startswith("_Review/UnknownDate/"):
        category = original.rsplit("/", 1)[-1]
        original = f"{category}/UnknownDate"

    place = places.lookup(record.get("geo"))

    if not place:
        return f"_Review/UnknownLocation/{original}"

    country = str(place["country"]).upper()

    if not re.fullmatch(r"[A-Z]{2}", country):
        return f"_Review/UnknownLocation/{original}"

    city = re.sub(
        r'[<>:"/\\|?*\x00-\x1f]',
        "_",
        str(place["city"])
    ).strip(". ")[:48]

    if not city:
        return f"_Review/UnknownLocation/{original}"

    return f"Locations/{country}/Near-{city}/{original}"


def content_destination_folder(record):
    original = destination_folder(record)

    if record.get("error"):
        return original

    if record.get("kind") == "video":
        return original

    if (
        original.startswith("Screenshots/")
        or original.endswith("/Screenshots")
    ):
        return original

    classification = record.get("classification") or {}
    category = classification.get("category", "Uncertain")

    if category == "Uncertain":
        return original

    if not isinstance(category, str):
        return original

    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9 _-]{0,40}", category):
        return original

    date, _ = capture_date(record)

    if date:
        return f"Content/{category}/{date.year}/{date.month:02d}"

    return f"Content/{category}/UnknownDate"


def hybrid_destination_folder(record, places):
    location = location_destination_folder(record, places)

    if location.startswith("Locations/"):
        return location

    return content_destination_folder(record)
