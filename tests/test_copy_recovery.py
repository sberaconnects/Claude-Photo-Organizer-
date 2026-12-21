"""Verify interrupted copy recovery without accessing real photos."""

import hashlib
import tempfile
import unittest

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from offline_workflow import apply, save_json


class CopyRecoveryTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        base = Path(self.temp.name)

        self.source = base / "source"
        self.dest = base / "destination"
        self.work = base / "work"

        for folder in (self.source, self.dest, self.work):
            folder.mkdir()

        self.entries = []

        for i in range(3):
            content = f"synthetic-photo-{i}".encode()
            name = f"photo-{i}.jpg"

            path = self.source / name
            path.write_bytes(content)

            self.entries.append({
                "id": i,
                "source": str(path),
                "target": name,
                "sha256": hashlib.sha256(content).hexdigest(),
                "bytes": len(content),
                "status": "copy",
            })

        self.plan = {
            "id": "recovery-test",
            "source": str(self.source),
            "destination": str(self.dest),
            "strategy": "date",
            "entries": self.entries,
            "summary": {
                "files": 3,
                "copy": 3,
                "duplicates": 0,
                "already_present": 0,
                "copy_bytes": sum(
                    e["bytes"] for e in self.entries
                ),
            }
        }

        save_json(
            self.work / "offline-plan.json",
            self.plan,
        )

    def test_interruption_and_resume(self):
        completed = []

        first = apply(
            self.plan["id"],
            self.work,
            progress=lambda *args: completed.append(args),
            cancelled=lambda: len(completed) >= 1,
        )

        self.assertEqual(first["status"], "cancelled")
        self.assertEqual(first["processed"], 1)

        target = self.dest / "photo-0.jpg"
        before = target.stat()

        remaining = sum(
            e["bytes"] for e in self.entries[1:]
        )

        with patch(
            "offline_workflow.shutil.disk_usage",
            return_value=SimpleNamespace(free=remaining),
        ):
            resumed = apply(
                self.plan["id"],
                self.work,
            )

        self.assertEqual(resumed["status"], "complete")
        self.assertEqual(resumed["processed"], 3)

        self.assertEqual(
            resumed["results"][0]["result"],
            "verified_skip",
        )

        self.assertEqual(before.st_ino, target.stat().st_ino)
        self.assertEqual(before.st_mtime_ns, target.stat().st_mtime_ns)

        for entry in self.entries:
            original = Path(entry["source"])
            destination = self.dest / entry["target"]

            self.assertEqual(
                original.read_bytes(),
                destination.read_bytes(),
            )

        self.assertEqual(len(list(self.dest.iterdir())), 3)

    def test_conflicting_file_not_overwritten(self):
        target = self.dest / "photo-0.jpg"
        target.write_bytes(b"existing unrelated file")

        with self.assertRaises(RuntimeError):
            apply(self.plan["id"], self.work)

        self.assertEqual(
            target.read_bytes(),
            b"existing unrelated file",
        )

        self.assertFalse((self.dest / "photo-1.jpg").exists())

    def test_symbolic_link_rejected(self):
        original = self.source / "photo-0.jpg"
        target = self.dest / "photo-0.jpg"
        target.symlink_to(original)

        with self.assertRaises(ValueError):
            apply(self.plan["id"], self.work)

        self.assertTrue(target.is_symlink())

    def test_changed_source_rejected(self):
        apply(self.plan["id"], self.work)

        target = self.dest / "photo-0.jpg"
        before = target.read_bytes()

        (self.source / "photo-0.jpg").write_bytes(b"changed")

        with self.assertRaises(RuntimeError):
            apply(self.plan["id"], self.work)

        self.assertEqual(target.read_bytes(), before)



    def test_checkpoint_reuse_without_rehash(self):
        apply(self.plan["id"], self.work)

        with patch(
            "copy_rules.file_hash",
            side_effect=AssertionError("Unnecessary rehash"),
        ):
            report = apply(self.plan["id"], self.work)

        self.assertEqual(report["status"], "complete")

        self.assertTrue(all(
            r["checkpoint_reused"]
            for r in report["results"]
        ))

    def test_continue_after_changed_source(self):
        original = self.source / "photo-0.jpg"
        original.write_bytes(b"changed content")

        report = apply(
            self.plan["id"],
            self.work,
            continue_on_error=True,
        )

        self.assertEqual(
            report["status"],
            "complete_with_errors",
        )

        self.assertEqual(report["failed"], 1)
        self.assertEqual(report["verified"], 2)

        self.assertFalse(
            (self.dest / "photo-0.jpg").exists()
        )

        self.assertTrue(
            (self.dest / "photo-1.jpg").exists()
        )

        self.assertTrue(
            (self.dest / "photo-2.jpg").exists()
        )

        self.assertEqual(
            original.read_bytes(),
            b"changed content",
        )

        import sqlite3

        with sqlite3.connect(
            self.work / "copy-checkpoints.sqlite3"
        ) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM copy_failures"
            ).fetchone()[0]

        self.assertEqual(count, 1)

        # Restore the synthetic original and retry.
        original.write_bytes(b"synthetic-photo-0")

        retried = apply(
            self.plan["id"],
            self.work,
            continue_on_error=True,
        )

        self.assertEqual(retried["status"], "complete")
        self.assertEqual(retried["failed"], 0)

        self.assertTrue(
            retried["results"][1]["checkpoint_reused"]
        )

        self.assertTrue(
            retried["results"][2]["checkpoint_reused"]
        )

        with sqlite3.connect(
            self.work / "copy-checkpoints.sqlite3"
        ) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM copy_failures"
            ).fetchone()[0]

        self.assertEqual(count, 0)

    def test_continue_after_destination_conflict(self):
        target = self.dest / "photo-0.jpg"
        target.write_bytes(b"unrelated file")

        report = apply(
            self.plan["id"],
            self.work,
            continue_on_error=True,
        )

        self.assertEqual(
            report["status"],
            "complete_with_errors",
        )

        self.assertEqual(report["failed"], 1)
        self.assertEqual(report["verified"], 2)

        self.assertEqual(
            target.read_bytes(),
            b"unrelated file",
        )

    def test_persistent_io_failure_remains_fatal(self):
        import errno

        with patch(
            "copy_rules.shutil.copy2",
            side_effect=OSError(errno.EIO, "Test I/O failure"),
        ) as copied, patch("copy_rules.time.sleep"):

            with self.assertRaises(OSError):
                apply(
                    self.plan["id"],
                    self.work,
                    continue_on_error=True,
                )

        self.assertEqual(copied.call_count, 3)

        self.assertFalse(
            (self.dest / "photo-0.jpg").exists()
        )

    def test_transient_io_failure_retried(self):
        import errno
        import shutil

        real_copy = shutil.copy2
        attempts = 0

        def copy_with_retry(*args, **kwargs):
            nonlocal attempts

            attempts += 1

            if attempts == 1:
                raise OSError(errno.EAGAIN, "Temporary error")

            return real_copy(*args, **kwargs)

        with patch(
            "copy_rules.shutil.copy2",
            side_effect=copy_with_retry,
        ), patch("copy_rules.time.sleep"):

            report = apply(self.plan["id"], self.work)

        self.assertEqual(report["status"], "complete")
        self.assertEqual(attempts, 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
