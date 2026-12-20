"""Generate an offline organization plan without copying photos."""

import hashlib
from job_control import check_cancelled
import os
from pathlib import Path

from rules import (
    destination_folder,
    location_destination_folder,
    content_destination_folder,
    hybrid_destination_folder,
)


def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_plan(records, destination, strategy="date", places=None,
               cancelled=None, existing_hashes=None):

    if strategy not in ("date", "location", "content", "hybrid", "events"):
        raise ValueError("Unsupported organization strategy")

    if strategy in ("location", "hybrid") and places is None:
        from geo_places import GeoPlaces
        places = GeoPlaces()

    event_folders = {}

    if strategy == "events":
        from event_rules import build_event_folders

        if places is None:
            try:
                from geo_places import GeoPlaces
                places = GeoPlaces()
            except (FileNotFoundError, ImportError):
                places = None

        event_folders = build_event_folders(
            records,
            places=places,
            cancelled=cancelled,
        )

    destination = Path(destination).resolve()
    seen_hashes = {}
    existing_hashes = existing_hashes or {}
    reserved = set()
    plan = []

    for record in records:
        check_cancelled(cancelled)
        name = record["name"]

        if Path(name).name != name or name in (".", ".."):
            raise ValueError(f"Invalid filename: {name}")

        digest = record["sha256"]
        if strategy == "events":
            folder = event_folders.get(
                record["id"]
            ) or destination_folder(record)

        elif strategy == "location":
            folder = location_destination_folder(record, places)
        elif strategy == "content":
            folder = content_destination_folder(record)
        elif strategy == "hybrid":
            folder = hybrid_destination_folder(record, places)
        else:
            folder = destination_folder(record)

        entry = {
            "id": record["id"],
            "source": record["path"],
            "sha256": digest,
            "bytes": record["bytes"],
        }

        if digest in seen_hashes:
            entry.update(
                status="duplicate",
                target=seen_hashes[digest],
            )
            plan.append(entry)
            continue

        if digest in existing_hashes:
            relative = existing_hashes[digest]
            target = destination / relative

            if not target.resolve().is_relative_to(destination):
                raise ValueError("Indexed target escapes destination")

            reserved.add(target)
            seen_hashes[digest] = relative

            entry.update(
                status="already_present",
                target=relative,
                match="destination_index",
            )

            plan.append(entry)
            continue

        target = destination / folder / name
        stem = target.stem
        suffix = target.suffix
        counter = 0

        while True:
            if not target.resolve().is_relative_to(destination):
                raise ValueError("Target escapes destination folder")

            if target not in reserved:
                if not os.path.lexists(target):
                    status = "copy"
                    break

                if (
                    not target.is_symlink()
                    and target.is_file()
                    and target.stat().st_size == record["bytes"]
                    and file_hash(target) == digest
                ):
                    status = "already_present"
                    break

            counter += 1
            target = destination / folder / (
                f"{stem}__{digest[:12]}_{counter}{suffix}"
            )

        reserved.add(target)
        relative = str(target.relative_to(destination))
        seen_hashes[digest] = relative

        entry.update(status=status, target=relative)
        plan.append(entry)

    return plan
