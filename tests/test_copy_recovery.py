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


if __name__ == "__main__":
    unittest.main(verbosity=2)
