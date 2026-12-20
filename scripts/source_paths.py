"""Translate familiar paths into mounted source locations."""

import os
import re
from pathlib import Path


def normalize_source(root, value):
    root = Path(root)
    raw = value.strip().strip('"').replace("\\", "/")

    mounts = {
        p.name.casefold(): p.name
        for p in root.iterdir()
        if p.is_dir() and not p.is_symlink()
        and not p.name.startswith(".")
    }

    def share_path(share, remainder):
        for name in mounts.values():
            if "-" in name:
                _, label = name.split("-", 1)
                if label.casefold() == share.casefold():
                    return "/".join(
                        p for p in (name, remainder) if p
                    )

        raise ValueError(f"Share is not mounted: {share}")

    # Windows mapped drive, for example V:/Photos
    match = re.match(r"^([A-Za-z]):(?:/|$)", raw)

    if match:
        drive = match.group(1).upper()
        remainder = raw[match.end():]

        for name in mounts.values():
            if name.upper().startswith(drive + "-"):
                return "/".join(
                    p for p in (name, remainder) if p
                )

        raise ValueError(
            "Drive is not mounted on the server. "
            "Use Browse this PC for local Windows folders."
        )

    # UNC / SMB path
    if raw.startswith("//"):
        parts = raw[2:].split("/")

        if len(parts) < 2:
            raise ValueError("Invalid SMB path")

        hosts = (
            os.environ.get("PHOTO_ALLOWED_HOSTS", "")
            + "," + os.environ.get("PHOTO_SMB_HOSTS", "")
        )

        allowed = {
            h.strip().casefold()
            for h in hosts.split(",")
        }

        if parts[0].casefold() not in allowed:
            raise ValueError("SMB server is not authorized")

        return share_path(parts[1], "/".join(parts[2:]))

    # Full Linux paths to configured storage
    upload_root = os.environ.get("PHOTO_HOST_UPLOAD_ROOT")

    if upload_root and raw.startswith(upload_root + "/"):
        return "WindowsPC/" + raw[len(upload_root)+1:]

    host_root = os.environ.get("PHOTO_HOST_STORAGE_ROOT")

    if host_root and raw.startswith(host_root + "/"):
        relative = raw[len(host_root)+1:]
        share, _, remainder = relative.partition("/")
        return share_path(share, remainder)

    # Full container path
    if raw.startswith(str(root) + "/"):
        return raw[len(str(root))+1:]

    if raw.startswith("/") or ":" in raw:
        raise ValueError("Path is not a configured source location")

    # Existing relative path
    return raw
