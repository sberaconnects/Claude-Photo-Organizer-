"""Offline workflow with explicit plan approval."""

import json
from job_control import check_cancelled
import os
import shutil
import tempfile
import uuid
from pathlib import Path

from plan_rules import build_plan
from copy_rules import execute_plan
from destination_index import index_destination


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fd, temporary = tempfile.mkstemp(dir=path.parent)

    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())

        os.replace(temporary, path)

    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def prepare(records, source, destination, workspace,
            strategy="date", cancelled=None, destination_progress=None):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).resolve()
    workspace = Path(workspace)

    if (
        source.is_relative_to(destination)
        or destination.is_relative_to(source)
    ):
        raise ValueError("Source and destination overlap")

    for record in records:
        check_cancelled(cancelled)
        path = Path(record["path"]).resolve(strict=True)

        if not path.is_relative_to(source):
            raise ValueError("Inventory contains an invalid source path")

    existing_hashes = index_destination(
        destination,
        workspace,
        records,
        cancelled=cancelled,
        progress=destination_progress,
    )

    entries = build_plan(
        records,
        destination,
        strategy=strategy,
        cancelled=cancelled,
        existing_hashes=existing_hashes,
    )

    summary = {
        "files": len(entries),
        "copy": sum(e["status"] == "copy" for e in entries),
        "duplicates": sum(
            e["status"] == "duplicate" for e in entries
        ),
        "already_present": sum(
            e["status"] == "already_present" for e in entries
        ),
        "copy_bytes": sum(
            e["bytes"] for e in entries
            if e["status"] == "copy"
        ),
    }

    plan = {
        "id": uuid.uuid4().hex,
        "source": str(source),
        "destination": str(destination),
        "strategy": strategy,
        "summary": summary,
        "entries": entries,
    }

    save_json(workspace / "offline-plan.json", plan)

    return plan


def apply(plan_id, workspace, progress=None, cancelled=None):
    workspace = Path(workspace)
    plan = json.loads(
        (workspace / "offline-plan.json").read_text()
    )

    if plan_id != plan["id"]:
        raise ValueError("Approval does not match the current plan")

    existing = Path(plan["destination"])

    while not existing.exists():
        existing = existing.parent

    free = shutil.disk_usage(existing).free

    destination = Path(plan["destination"]).resolve(strict=True)
    remaining_bytes = 0

    for entry in plan["entries"]:
        if entry["status"] != "copy":
            continue

        target = destination / entry["target"]

        if not target.resolve().is_relative_to(destination):
            raise ValueError("Target outside destination")

        if target.is_symlink():
            raise ValueError(f"Symbolic link at destination: {target}")

        if not target.exists():
            remaining_bytes += entry["bytes"]

    if remaining_bytes > free:
        raise RuntimeError("Not enough free destination space")

    results = execute_plan(
        plan["entries"],
        plan["source"],
        plan["destination"],
        progress=progress,
        cancelled=cancelled,
    )

    report = {
        "id": plan["id"],
        "summary": plan["summary"],
        "results": results,
        "status": "complete" if len(results) == len(plan["entries"]) else "cancelled",
        "processed": len(results),
        "remaining": len(plan["entries"]) - len(results),
    }

    save_json(
        workspace / f"report-{plan_id}.json",
        report,
    )

    return report
