"""Conservative time and location based event grouping."""

import math
import re

from collections import defaultdict

from job_control import check_cancelled
from photo_metadata import valid_coordinates
from rules import capture_date, destination_folder


MIN_EVENT_FILES = 4
EVENT_RADIUS_KM = 75
MAX_EVENT_DAYS = 7


def distance_km(a, b):
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)

    value = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1)
        * math.cos(lat2)
        * math.sin((lon2 - lon1) / 2) ** 2
    )

    return 6371.0088 * 2 * math.asin(
        math.sqrt(min(1.0, max(0.0, value)))
    )


def coordinates(record):
    value = record.get("geo")

    if isinstance(value, (list, tuple)) and len(value) == 2:
        return valid_coordinates(*value)

    return None


def unique_records(records):
    return list({
        record["sha256"]: record
        for record in records
    }.values())


def closest_group(groups, point):

    candidates = [
        (distance_km(group["anchor"], point), group)
        for group in groups
        if group["anchor"] is not None
    ]

    if not candidates:
        return None

    distance, group = min(candidates, key=lambda x: x[0])

    return group if distance <= EVENT_RADIUS_KM else None


def cluster_day(records, cancelled=None):
    clusters = []
    unknown = []

    for record in records:
        check_cancelled(cancelled)

        point = coordinates(record)

        if point is None:
            unknown.append(record)
            continue

        group = closest_group(clusters, point)

        if group is None:
            group = {
                "anchor": point,
                "records": [],
            }

            clusters.append(group)

        group["records"].append(record)

    # Unlocated photos can join a same-day geographical group
    # only when there is one clear group with supporting evidence.
    if len(clusters) == 1:
        if len(unique_records(clusters[0]["records"])) >= 2:
            clusters[0]["records"].extend(unknown)

    elif not clusters and unknown:
        clusters.append({
            "anchor": None,
            "records": unknown,
        })

    # If multiple geographical groups exist, leave unlocated
    # records to chronological sorting rather than guessing.

    return clusters


def event_label(group, places):
    parts = []

    if places is not None and group["anchor"] is not None:
        place = places.lookup(group["anchor"])

        if place:
            city = re.sub(
                r'[<>:"/\\|?*\x00-\x1f]',
                "_",
                str(place["city"]),
            ).strip(". ")[:48]

            country = str(place["country"]).upper()

            if city and re.fullmatch(r"[A-Z]{2}", country):
                parts.append(f"Near-{city}-{country}")

    photos = [
        record for record in unique_records(group["records"])
        if record.get("kind") == "photo"
    ]

    celebrations = sum(
        (record.get("classification") or {}).get("category")
        == "Celebrations"
        for record in photos
    )

    if (
        len(photos) >= 4
        and celebrations >= 3
        and celebrations / len(photos) >= 0.6
    ):
        parts.append("Celebration")

    return "_".join(parts) or "Event"


def build_event_folders(records, places=None, cancelled=None):
    days = defaultdict(list)

    for record in records:
        check_cancelled(cancelled)

        original = destination_folder(record)

        if (
            record.get("error")
            or original.startswith("Screenshots/")
            or original.endswith("/Screenshots")
        ):
            continue

        day, date_source = capture_date(record)

        # Require metadata or sidecar dates for event grouping.
        if day and date_source in ("metadata", "sidecar"):
            days[day].append(record)

    events = []
    previous = []
    previous_day = None

    for day in sorted(days):
        check_cancelled(cancelled)

        if previous_day is None or (day - previous_day).days != 1:
            previous = []

        clusters = cluster_day(
            sorted(days[day], key=lambda r: r["path"]),
            cancelled=cancelled,
        )

        available = [
            group for group in previous
            if (day - group["start"]).days < MAX_EVENT_DAYS
        ]

        current = []

        for cluster in clusters:
            check_cancelled(cancelled)

            anchor = cluster["anchor"]

            group = (
                closest_group(available, anchor)
                if anchor is not None
                else None
            )

            if group is None:
                group = {
                    "start": day,
                    "last": day,
                    "anchor": anchor,
                    "records": [],
                }

                events.append(group)

            else:
                available.remove(group)

            group["last"] = day
            group["records"].extend(cluster["records"])
            current.append(group)

        previous = current
        previous_day = day

    folders = {}
    names = defaultdict(int)

    for group in events:
        check_cancelled(cancelled)

        if len(unique_records(group["records"])) < MIN_EVENT_FILES:
            continue

        start = group["start"]
        end = group["last"]

        date_label = str(start)

        if end != start:
            date_label += f"_to_{end}"

        label = event_label(group, places)

        name = f"Events/{start.year}/{date_label}_{label}"

        names[name] += 1

        if names[name] > 1:
            name += f"_{names[name]:02d}"

        for record in group["records"]:
            category = (
                "Videos"
                if record.get("kind") == "video"
                else "Photos"
            )

            folders[record["id"]] = f"{name}/{category}"

    return folders
