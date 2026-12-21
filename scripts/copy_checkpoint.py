"""Persistent verification checkpoints for approved copy plans."""

import json
import os
import sqlite3
import time

from contextlib import closing
from pathlib import Path


def checkpoint_count(path, plan_id):
    path = Path(path)

    if not path.is_file():
        return 0

    try:
        with closing(sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro",
            uri=True,
            timeout=10,
        )) as db:
            return db.execute("""
                SELECT COUNT(*) FROM copy_checkpoints
                WHERE plan_id = ?
            """, (plan_id,)).fetchone()[0]

    except sqlite3.Error:
        return 0


def read_failures(path, plan_id):
    path = Path(path)

    if not path.is_file():
        return []

    with closing(sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    )) as db:
        return [
            {
                "entry_id": row[0],
                "error": row[1],
                "attempts": row[2],
                "updated_at": row[3],
            }
            for row in db.execute("""
                SELECT entry_id, error, attempts, updated_at
                FROM copy_failures
                WHERE plan_id = ?
                ORDER BY entry_id
            """, (plan_id,))
        ]


class CopyCheckpoint:

    def __init__(self, path, plan_id, reuse_enabled=True):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        path.chmod(0o600)

        self.plan_id = plan_id
        self.reuse_enabled = reuse_enabled
        self.pending = 0
        self.last_commit = time.monotonic()

        self.db = sqlite3.connect(path, timeout=30)

        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")

        self.db.execute("""
            CREATE TABLE IF NOT EXISTS copy_checkpoints (
                plan_id TEXT NOT NULL,
                entry_id INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                source_identity TEXT NOT NULL,
                target_identity TEXT NOT NULL,
                PRIMARY KEY (plan_id, entry_id)
            )
        """)

        self.db.execute("""
            CREATE TABLE IF NOT EXISTS copy_failures (
                plan_id TEXT NOT NULL,
                entry_id INTEGER NOT NULL,
                error TEXT NOT NULL,
                attempts INTEGER NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (plan_id, entry_id)
            )
        """)

        self.db.commit()

    def matches(self, entry, source, target):
        if not self.reuse_enabled or source is None or target is None:
            return False

        row = self.db.execute("""
            SELECT 1 FROM copy_checkpoints
            WHERE plan_id = ?
              AND entry_id = ?
              AND sha256 = ?
              AND source_identity = ?
              AND target_identity = ?
        """, (
            self.plan_id,
            entry["id"],
            entry["sha256"],
            json.dumps(source),
            json.dumps(target),
        )).fetchone()

        return row is not None

    def remember(self, entry, source, target):
        self.db.execute("""
            INSERT OR REPLACE INTO copy_checkpoints
            VALUES (?, ?, ?, ?, ?)
        """, (
            self.plan_id,
            entry["id"],
            entry["sha256"],
            json.dumps(source),
            json.dumps(target),
        ))

        self.db.execute("""
            DELETE FROM copy_failures
            WHERE plan_id = ? AND entry_id = ?
        """, (self.plan_id, entry["id"]))

        self.pending += 1

        if (
            self.pending >= 25
            or time.monotonic() - self.last_commit >= 2
        ):
            self.flush()

    def record_failure(self, entry, error, attempts):
        self.db.execute("""
            DELETE FROM copy_checkpoints
            WHERE plan_id = ? AND entry_id = ?
        """, (self.plan_id, entry["id"]))

        self.db.execute("""
            INSERT OR REPLACE INTO copy_failures
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        """, (
            self.plan_id,
            entry["id"],
            str(error),
            attempts,
        ))

        self.flush()

    def flush(self):
        self.db.commit()
        self.pending = 0
        self.last_commit = time.monotonic()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            self.flush()
        finally:
            self.db.close()
