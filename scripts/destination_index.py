"""Persistent exact-content index of permitted destination files."""

import json
import os
import sqlite3

from contextlib import closing
from pathlib import Path

from common import IMG, VID
from job_control import check_cancelled
from path_policy import allowed_parts
from plan_rules import file_hash
from scan_cache import file_identity


def index_destination(
    destination,
    workspace,
    records,
    cancelled=None,
    progress=None,
):
    root = Path(destination).resolve(strict=True)

    if not root.is_dir():
        raise ValueError("Invalid destination folder")

    wanted_hashes = {r["sha256"] for r in records}
    wanted_sizes = {r["bytes"] for r in records}

    if not wanted_hashes:
        return {}

    db_path = Path(workspace) / "destination-index.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    fd = os.open(db_path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    db_path.chmod(0o600)

    matches = {}

    checked = 0
    hashed = 0
    cached = 0

    root_device = root.stat().st_dev

    def walk_error(error):
        raise error

    with closing(sqlite3.connect(db_path, timeout=30)) as db:
        with db:
            db.execute("PRAGMA journal_mode=WAL")

            db.execute("""
                CREATE TABLE IF NOT EXISTS destination_files (
                    path TEXT PRIMARY KEY,
                    identity TEXT NOT NULL,
                    sha256 TEXT NOT NULL
                )
            """)

            for directory, dirs, names in os.walk(
                root,
                followlinks=False,
                onerror=walk_error,
            ):
                check_cancelled(cancelled)

                folder = Path(directory)

                dirs[:] = sorted(
                    d for d in dirs
                    if not (folder / d).is_symlink()
                    and (folder / d).stat().st_dev == root_device
                    and allowed_parts(
                        (folder / d).relative_to(root).parts,
                        allow_output=True,
                    )
                )

                for name in sorted(names):
                    check_cancelled(cancelled)

                    path = folder / name
                    relative = path.relative_to(root)

                    if (
                        path.suffix.lower() not in IMG | VID
                        or path.is_symlink()
                        or not path.is_file()
                        or not allowed_parts(
                            relative.parts,
                            allow_output=True,
                        )
                    ):
                        continue

                    info = file_identity(path)

                    if info[1] != root_device:
                        continue

                    # Equal content must have equal file size.
                    if info[3] not in wanted_sizes:
                        continue

                    identity = json.dumps(info)

                    row = db.execute("""
                        SELECT sha256 FROM destination_files
                        WHERE path = ? AND identity = ?
                    """, (str(path), identity)).fetchone()

                    if row:
                        digest = row[0]
                        cached += 1
                    else:
                        digest = file_hash(path)
                        hashed += 1

                    if info != file_identity(path):
                        raise RuntimeError(
                            f"Destination changed during indexing: {path}"
                        )

                    if not row:
                        db.execute("""
                            INSERT OR REPLACE INTO destination_files
                            VALUES (?, ?, ?)
                        """, (str(path), identity, digest))

                    if digest in wanted_hashes:
                        matches.setdefault(digest, str(relative))

                    checked += 1

                    if checked % 100 == 0:
                        db.commit()

                        if progress:
                            progress(checked, hashed, cached)

    if progress:
        progress(checked, hashed, cached)

    return matches
