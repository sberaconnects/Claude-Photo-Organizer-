"""Persistent local metadata and thumbnail cache."""

import hashlib
import json
import os
import sqlite3
import stat
import threading
from importlib.metadata import version, PackageNotFoundError
from pathlib import Path


def file_identity(path):
    if path is None:
        return None

    info = os.stat(path, follow_symlinks=False)

    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Not a regular file: {path}")

    return [
        os.path.abspath(path),
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    ]


def fingerprint(path, sidecar):
    return json.dumps(
        [file_identity(path), file_identity(sidecar)],
        separators=(",", ":"),
    )


def cache_version(ffmpeg_available):
    digest = hashlib.sha256()
    folder = Path(__file__).parent

    for name in (
        "scan.py",
        "scan_cache.py",
        "photo_metadata.py",
    ):
        digest.update((folder / name).read_bytes())

    for package in (
        "Pillow",
        "pillow-heif",
        "ImageHash",
        "numpy",
        "scipy",
    ):
        try:
            digest.update(version(package).encode())
        except PackageNotFoundError:
            digest.update(b"missing")

    digest.update(str(bool(ffmpeg_available)).encode())

    return digest.hexdigest()


class ScanCache:

    def __init__(self, path, revision):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        path.chmod(0o600)

        self.revision = revision
        self.lock = threading.Lock()
        self.pending = 0
        self.hits = 0
        self.misses = 0

        self.db = sqlite3.connect(
            path,
            timeout=30,
            check_same_thread=False,
        )

        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")

        self.db.execute("""
            CREATE TABLE IF NOT EXISTS scan_cache_v1 (
                path TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                revision TEXT NOT NULL,
                record TEXT NOT NULL,
                thumbnail BLOB NOT NULL,
                mini BLOB NOT NULL
            )
        """)

        self.db.commit()

    def get(self, path, signature):

        with self.lock:
            row = self.db.execute("""
                SELECT record, thumbnail, mini
                FROM scan_cache_v1
                WHERE path = ?
                  AND fingerprint = ?
                  AND revision = ?
            """, (path, signature, self.revision)).fetchone()

            if row:
                self.hits += 1
                return json.loads(row[0]), row[1], row[2]

            self.misses += 1
            return None

    def put(self, path, signature, record, thumbnail, mini):

        with self.lock:
            self.db.execute("""
                INSERT OR REPLACE INTO scan_cache_v1
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                path,
                signature,
                self.revision,
                json.dumps(record),
                thumbnail,
                mini,
            ))

            self.pending += 1

            if self.pending >= 25:
                self.db.commit()
                self.pending = 0

    def close(self):
        with self.lock:
            self.db.commit()
            self.db.close()
