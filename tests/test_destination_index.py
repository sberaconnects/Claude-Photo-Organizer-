"""Test persistent cross-collection duplicate detection."""

import hashlib
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from destination_index import index_destination
from offline_workflow import prepare, apply


class DestinationIndexTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        base = Path(self.temp.name)

        self.source = base / "source"
        self.dest = base / "destination"
        self.work = base / "work"

        for folder in (self.source, self.dest, self.work):
            folder.mkdir()

        content = b"synthetic-photo-content"

        self.original = self.source / "IMG_20200801.jpg"
        self.original.write_bytes(content)

        self.record = {
            "id": 0,
            "path": str(self.original),
            "name": self.original.name,
            "kind": "photo",
            "bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }

        self.existing = self.dest / "OlderCollection" / "renamed.jpg"
        self.existing.parent.mkdir()
        self.existing.write_bytes(content)

    def test_renamed_duplicate(self):
        plan = prepare(
            [self.record],
            self.source,
            self.dest,
            self.work,
        )

        self.assertEqual(plan["summary"]["copy"], 0)
        self.assertEqual(plan["summary"]["already_present"], 1)

        self.assertEqual(
            plan["entries"][0]["target"],
            "OlderCollection/renamed.jpg",
        )

        report = apply(plan["id"], self.work)

        self.assertEqual(
            report["results"][0]["result"],
            "verified_skip",
        )

        self.assertTrue(self.original.exists())

    def test_cached_destination_hash(self):
        index_destination(
            self.dest, self.work, [self.record]
        )

        with patch(
            "destination_index.file_hash",
            side_effect=AssertionError("Unnecessary rehash"),
        ):
            matches = index_destination(
                self.dest, self.work, [self.record]
            )

        self.assertIn(self.record["sha256"], matches)

    def test_modified_destination_detected(self):
        index_destination(
            self.dest, self.work, [self.record]
        )

        self.existing.write_bytes(
            b"x" * self.record["bytes"]
        )

        matches = index_destination(
            self.dest, self.work, [self.record]
        )

        self.assertNotIn(self.record["sha256"], matches)

    def test_deleted_destination_detected(self):
        index_destination(
            self.dest, self.work, [self.record]
        )

        self.existing.unlink()

        matches = index_destination(
            self.dest, self.work, [self.record]
        )

        self.assertEqual(matches, {})

    def test_other_destination_is_independent(self):
        index_destination(
            self.dest, self.work, [self.record]
        )

        other = self.dest.parent / "another-backup"
        other.mkdir()

        matches = index_destination(
            other, self.work, [self.record]
        )

        self.assertEqual(matches, {})

    def test_hidden_and_symlink_files_excluded(self):
        self.existing.unlink()

        hidden = self.dest / ".hidden.jpg"
        hidden.write_bytes(self.original.read_bytes())

        link = self.dest / "link.jpg"
        link.symlink_to(self.original)

        matches = index_destination(
            self.dest, self.work, [self.record]
        )

        self.assertEqual(matches, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
