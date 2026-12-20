"""Tests for conservative Smart Events organization."""

import tempfile
import unittest

from datetime import date, timedelta

from event_rules import build_event_folders
from plan_rules import build_plan


class FakePlaces:

    def lookup(self, point):
        return {
            "city": "Stuttgart" if point[0] > 45 else "Rome",
            "country": "DE" if point[0] > 45 else "IT",
        }


def record(i, day, geo=None, kind="photo", **extra):
    result = {
        "id": i,
        "path": f"/synthetic/{i}.jpg",
        "name": f"photo-{i}.jpg",
        "kind": kind,
        "sha256": f"{i:064x}",
        "bytes": 1000,
        "capture_date": f"{day} 12:00:00",
    }

    if geo is not None:
        result["geo"] = geo

    result.update(extra)

    return result


class EventTests(unittest.TestCase):

    def test_multi_day_event(self):
        records = [
            record(
                i,
                "2026-08-25" if i < 2 else "2026-08-26",
                [48.68, 9.01],
                kind="video" if i == 3 else "photo",
            )
            for i in range(4)
        ]

        folders = build_event_folders(records, FakePlaces())

        expected = (
            "Events/2026/"
            "2026-08-25_to_2026-08-26_Near-Stuttgart-DE"
        )

        self.assertEqual(len(folders), 4)

        self.assertEqual(folders[0], expected + "/Photos")
        self.assertEqual(folders[3], expected + "/Videos")

    def test_distant_same_day_groups(self):
        records = [
            record(i, "2026-08-25", [48.68, 9.01])
            for i in range(4)
        ]

        records += [
            record(i, "2026-08-25", [41.90, 12.49])
            for i in range(4, 8)
        ]

        records.append(record(8, "2026-08-25"))

        folders = build_event_folders(records, FakePlaces())

        self.assertIn("Near-Stuttgart-DE", folders[0])
        self.assertIn("Near-Rome-IT", folders[4])

        self.assertNotEqual(folders[0], folders[4])

        # No guessing which city the unlocated photo belongs to.
        self.assertNotIn(8, folders)

    def test_unknown_gps_neutral_grouping(self):
        records = [
            record(
                i,
                "2026-08-25" if i < 4 else "2026-08-26",
            )
            for i in range(8)
        ]

        folders = build_event_folders(records)

        self.assertEqual(
            folders[0],
            "Events/2026/2026-08-25_Event/Photos",
        )

        self.assertEqual(
            folders[4],
            "Events/2026/2026-08-26_Event/Photos",
        )

    def test_unambiguous_missing_gps(self):
        records = [
            record(i, "2026-08-25", [48.68, 9.01])
            for i in range(2)
        ]

        records += [
            record(i, "2026-08-25")
            for i in range(2, 4)
        ]

        folders = build_event_folders(records, FakePlaces())

        self.assertEqual(len(folders), 4)
        self.assertEqual(folders[0], folders[3])

    def test_duplicates_do_not_inflate_event_size(self):
        records = [
            record(
                i,
                "2026-08-25",
                sha256="a" * 64,
            )
            for i in range(10)
        ]

        self.assertEqual(build_event_folders(records), {})

    def test_date_gap_and_maximum_duration(self):
        records = [
            record(
                i,
                "2026-08-25" if i < 2 else "2026-08-27",
                [48.68, 9.01],
            )
            for i in range(4)
        ]

        self.assertEqual(build_event_folders(records), {})

        records = []

        for day in range(8):
            current = date(2026, 8, 1) + timedelta(days=day)

            for number in range(4):
                records.append(record(
                    day * 4 + number,
                    str(current),
                    [48.68, 9.01],
                ))

        folders = build_event_folders(records)

        self.assertIn("2026-08-01_to_2026-08-07", folders[0])
        self.assertIn("2026-08-08_Event", folders[28])
        self.assertNotEqual(folders[0], folders[28])

    def test_celebration_label_requires_evidence(self):
        records = [
            record(
                i,
                "2026-12-25",
                classification={
                    "category": "Celebrations" if i < 3 else "Uncertain"
                },
            )
            for i in range(4)
        ]

        folders = build_event_folders(records)

        self.assertIn("Celebration", folders[0])

        records[2]["classification"]["category"] = "Uncertain"

        folders = build_event_folders(records)

        self.assertNotIn("Celebration", folders[0])

    def test_planner_fallback(self):
        records = [
            record(0, "2026-08-25"),
            record(
                1,
                "2026-08-25",
                name="Screenshot_20260825.png",
            ),
            record(
                2,
                None,
                capture_date=None,
                name="IMG_20260825.jpg",
            ),
        ]

        with tempfile.TemporaryDirectory() as destination:
            plan = build_plan(
                records,
                destination,
                strategy="events",
                places=FakePlaces(),
            )

        self.assertEqual(
            plan[0]["target"],
            "Photos/2026/08/photo-0.jpg",
        )

        self.assertEqual(
            plan[1]["target"],
            "Screenshots/2026/08/Screenshot_20260825.png",
        )

        self.assertEqual(
            plan[2]["target"],
            "Photos/2026/08/IMG_20260825.jpg",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
