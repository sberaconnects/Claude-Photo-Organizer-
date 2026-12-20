"""Bounded folder uploads from a browser to local server storage."""

import shutil
import threading
import uuid
from pathlib import Path

from common import IMG, VID

MAX_FILES = 1000
MAX_BYTES = 2 * 1024**3
RESERVE_BYTES = 1024**3


class UploadStore:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        self.lock = threading.Lock()
        self.active = None

    def begin(self, count, size):
        if type(count) is not int or not 1 <= count <= MAX_FILES:
            raise ValueError("Upload file count exceeds limit")

        if type(size) is not int or not 0 < size <= MAX_BYTES:
            raise ValueError("Upload size exceeds 2 GiB limit")

        with self.lock:
            if self.active is not None:
                raise ValueError("Another upload is running")

            if shutil.disk_usage(self.root).free < size + RESERVE_BYTES:
                raise ValueError("Insufficient staging space")

            upload_id = uuid.uuid4().hex
            staging = self.root / f".partial-{upload_id}"

            staging.mkdir(mode=0o700)

            self.active = {
                "id": upload_id,
                "staging": staging,
                "count": count,
                "size": size,
                "received": 0,
                "bytes": 0,
            }

            return upload_id

    def get_session(self, upload_id):
        if not self.active or self.active["id"] != upload_id:
            raise ValueError("Upload session not found")

        return self.active

    def receive(self, upload_id, relative_path, size, stream):
        with self.lock:
            session = self.get_session(upload_id)

            if len(relative_path) > 2048 or "\\" in relative_path:
                raise ValueError("Invalid upload path")

            parts = relative_path.split("/")

            if any(
                not part or part.startswith(".") or "\x00" in part
                for part in parts
            ):
                raise ValueError("Invalid upload path")

            target = session["staging"].joinpath(*parts)

            if target.suffix.lower() not in IMG | VID | {".json"}:
                raise ValueError("Unsupported file format")

            if (
                size <= 0
                or session["bytes"] + size > session["size"]
                or session["received"] >= session["count"]
            ):
                raise ValueError("Upload exceeds declared size")

            target.parent.mkdir(parents=True, exist_ok=True)

            created = False

            try:
                with target.open("xb") as output:
                    created = True
                    remaining = size

                    while remaining:
                        chunk = stream.read(
                            min(1024 * 1024, remaining)
                        )

                        if not chunk:
                            raise ValueError("Incomplete upload")

                        output.write(chunk)
                        remaining -= len(chunk)

            except Exception:
                if created:
                    target.unlink(missing_ok=True)
                raise

            session["received"] += 1
            session["bytes"] += size

            return {
                "files": session["received"],
                "bytes": session["bytes"],
            }

    def finish(self, upload_id):
        with self.lock:
            session = self.get_session(upload_id)

            if (
                session["received"] != session["count"]
                or session["bytes"] != session["size"]
            ):
                raise ValueError("Upload is incomplete")

            destination = self.root / f"PC-{upload_id}"

            if destination.exists():
                raise ValueError("Upload destination already exists")

            session["staging"].rename(destination)
            self.active = None

            return destination

    def cancel(self, upload_id):
        with self.lock:
            session = self.get_session(upload_id)
            shutil.rmtree(session["staging"])
            self.active = None
