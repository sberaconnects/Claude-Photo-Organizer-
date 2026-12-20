"""Safely execute an approved rule-based organization plan."""

import os
import shutil
import tempfile
from pathlib import Path

from plan_rules import file_hash


def execute_plan(plan, source_root, destination, progress=None, cancelled=None):
    source_root = Path(source_root).resolve(strict=True)
    destination = Path(destination).resolve()

    if (
        destination.is_relative_to(source_root)
        or source_root.is_relative_to(destination)
    ):
        raise ValueError("Source and destination must not overlap")

    destination.mkdir(parents=True, exist_ok=True)

    results = []

    for index, entry in enumerate(plan, 1):
        if cancelled and cancelled():
            break
        source = Path(entry["source"]).resolve(strict=True)
        target = destination / entry["target"]
        digest = entry["sha256"]

        if not source.is_relative_to(source_root):
            raise ValueError("Source outside permitted folder")

        if not source.is_file():
            raise ValueError(f"Invalid source: {source}")

        if not target.resolve().is_relative_to(destination):
            raise ValueError("Target outside destination")

        existing_copy = (
            entry["status"] == "copy"
            and (target.exists() or target.is_symlink())
        )

        if entry["status"] in ("duplicate", "already_present") or existing_copy:
            if file_hash(source) != digest:
                raise RuntimeError(f"Source changed: {source}")

            if (
                target.is_symlink()
                or not target.is_file()
                or file_hash(target) != digest
            ):
                raise RuntimeError(f"Retained copy failed verification: {target}")

            results.append({
                **entry,
                "result": "verified_skip",
            })

        elif entry["status"] == "copy":
            target.parent.mkdir(parents=True, exist_ok=True)

            fd, temporary = tempfile.mkstemp(
                prefix=".photoorganizer-",
                dir=target.parent,
            )
            os.close(fd)

            try:
                shutil.copy2(source, temporary)

                if file_hash(temporary) != digest:
                    raise RuntimeError(f"Checksum mismatch: {source}")

                with open(temporary, "rb") as f:
                    os.fsync(f.fileno())

                # Publish without overwriting an existing file.
                os.link(temporary, target)

            finally:
                os.unlink(temporary)

            results.append({
                **entry,
                "result": "copied",
            })

        else:
            raise ValueError("Unknown plan operation")

        if progress:
            progress(results[-1], index, len(plan))

        if index % 25 == 0 or index == len(plan):
            print(
                f"PROGRESS {index} {len(plan)}",
                flush=True,
            )

    return results
