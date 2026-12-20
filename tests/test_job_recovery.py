"""Integration tests for persistent offline job recovery."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

from PIL import Image


class JobRecoveryTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        base = Path(self.temp.name)

        self.source = base / "source" / "photos"
        self.dest = base / "destination" / "sorted"

        self.source.mkdir(parents=True)
        self.dest.mkdir(parents=True)

        self.work = Path("/app/work")
        self.job_file = self.work / "offline-job.json"
        self.plan_file = self.work / "offline-plan.json"

        self.url = "http://127.0.0.1:18765"

        self.env = os.environ.copy()

        self.env.update({
            "HOST": "127.0.0.1",
            "PORT": "18765",
            "PHOTO_SOURCE_ROOT": str(self.source.parent),
            "PHOTO_DEST_ROOT": str(self.dest.parent),
            "PHOTO_DEFAULT_DESTINATION": "sorted",
            "PHOTO_ALLOWED_HOSTS": "127.0.0.1,localhost",
        })

        self.env.pop("PHOTO_AUTH_FILE", None)
        self.env.pop("PHOTO_UPLOAD_ROOT", None)

        self.server = None
        self.addCleanup(self.stop_server)

        for i, color in enumerate(("red", "green", "blue"), 1):
            Image.new(
                "RGB", (640, 480), color
            ).save(self.source / f"IMG_2020080{i}.jpg")

    def api(self, endpoint, data=None):
        body = (
            json.dumps(data).encode()
            if data is not None
            else None
        )

        request = Request(
            self.url + endpoint,
            data=body,
            headers={"Content-Type": "application/json"},
        )

        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def start_server(self):
        self.server = subprocess.Popen(
            [
                sys.executable,
                "-u",
                "/app/scripts/offline_server.py",
            ],
            env=self.env,
            cwd="/app",
        )

        deadline = time.monotonic() + 30

        while time.monotonic() < deadline:
            if self.server.poll() is not None:
                self.fail("Server exited during startup")

            try:
                return self.api("/api/state")
            except URLError:
                time.sleep(0.2)

        self.fail("Server did not start")

    def stop_server(self):
        if self.server is not None:
            if self.server.poll() is None:
                self.server.terminate()

                try:
                    self.server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.server.kill()
                    self.server.wait()

            self.server = None

    def wait_status(self, expected):
        deadline = time.monotonic() + 60

        while time.monotonic() < deadline:
            state = self.api("/api/state")

            if state["status"] == expected:
                return state

            if state["status"] == "error":
                self.fail(state.get("message", "Unknown error"))

            time.sleep(0.2)

        self.fail(f"Timeout waiting for {expected}")

    def modify_checkpoint(self, **values):
        job = json.loads(self.job_file.read_text())
        job.update(values)
        self.job_file.write_text(json.dumps(job))

    def test_persistent_recovery(self):
        initial = self.start_server()

        self.assertEqual(initial["status"], "idle")

        self.api("/api/scan", {
            "source": "photos",
            "destination": "sorted",
            "strategy": "date",
            "limit": 0,
        })

        ready = self.wait_status("ready")

        self.assertEqual(ready["summary"]["files"], 3)
        self.assertEqual(ready["summary"]["copy"], 3)

        plan_id = ready["plan_id"]

        visualization = self.api(
            "/api/visualization?mode=preview&limit=48&offset=0"
        )

        self.assertEqual(visualization["id"], plan_id)
        self.assertEqual(visualization["total"], 3)
        self.assertEqual(visualization["next_offset"], 0)
        self.assertEqual(len(visualization["items"]), 3)
        self.assertEqual(sum(visualization["groups"].values()), 3)

        print("PASS: Visualization API response contract")

        self.stop_server()
        restored = self.start_server()

        self.assertEqual(restored["status"], "ready")
        self.assertEqual(restored["plan_id"], plan_id)

        print("PASS: Preview restored after server restart")

        self.api("/api/approve", {
            "plan_id": plan_id,
        })

        complete = self.wait_status("complete")

        self.assertEqual(complete["done"], 3)

        plan = json.loads(self.plan_file.read_text())

        targets = [
            self.dest / entry["target"]
            for entry in plan["entries"]
        ]

        for target in targets:
            self.assertTrue(target.is_file())

        print("PASS: Restored plan copied and verified")

        self.stop_server()

        # Simulate interruption after the first successful copy.
        # Only synthetic test files are deleted here.
        for target in targets[1:]:
            target.unlink()

        preserved_inode = targets[0].stat().st_ino

        self.modify_checkpoint(
            status="copying",
            resume_kind="copy",
            done=1,
            copied=1,
        )

        interrupted = self.start_server()

        self.assertEqual(interrupted["status"], "interrupted")
        self.assertEqual(interrupted["resume_kind"], "copy")

        time.sleep(0.5)

        self.assertFalse(targets[1].exists())

        print("PASS: Interrupted copying does not auto-resume")

        with self.assertRaises(HTTPError):
            self.api("/api/resume", {
                "scan_id": "invalid-job",
            })

        self.api("/api/resume", {
            "scan_id": interrupted["scan_id"],
        })

        resumed = self.wait_status("complete")

        self.assertEqual(resumed["done"], 3)
        self.assertEqual(resumed["copied"], 2)
        self.assertEqual(resumed["verified_skip"], 1)

        self.assertEqual(
            preserved_inode,
            targets[0].stat().st_ino,
        )

        for entry in plan["entries"]:
            original = Path(entry["source"])
            target = self.dest / entry["target"]

            self.assertEqual(
                original.read_bytes(),
                target.read_bytes(),
            )

        print("PASS: Interrupted copy resumed safely")

        self.stop_server()

        self.modify_checkpoint(
            status="scanning",
            resume_kind="scan",
        )

        interrupted = self.start_server()

        self.assertEqual(interrupted["status"], "interrupted")
        self.assertEqual(interrupted["resume_kind"], "scan")

        self.api("/api/resume", {
            "scan_id": interrupted["scan_id"],
        })

        rescanned = self.wait_status("ready")

        self.assertNotEqual(
            rescanned["scan_id"],
            interrupted["scan_id"],
        )

        self.assertEqual(rescanned["summary"]["files"], 3)
        self.assertEqual(rescanned["summary"]["already_present"], 3)

        print("PASS: Interrupted scan resumed safely")


if __name__ == "__main__":
    unittest.main(verbosity=2)
