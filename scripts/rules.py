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
