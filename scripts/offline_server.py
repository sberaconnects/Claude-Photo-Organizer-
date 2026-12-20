"""Local web API for the offline photo organizer."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from common import DATA, WORK, ROOT, load
from offline_workflow import prepare, apply


PORT = int(os.environ.get("PORT", "8765"))
HOST = os.environ.get("HOST", "127.0.0.1")

SOURCES = Path(os.environ["PHOTO_SOURCE_ROOT"]).resolve(strict=True)
DESTINATION = Path(os.environ["PHOTO_DEST_ROOT"]).resolve(strict=True)

DASHBOARD = Path(ROOT) / "dashboard"

lock = threading.RLock()
state = {
    "status": "idle",
    "message": "",
    "done": 0,
    "total": 0,
}
current_plan = None


def update(**values):
    with lock:
        state.update(values)


def safe_path(root, relative):
    relative = Path(relative or ".")

    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Invalid folder path")

    target = (root / relative).resolve()

    if not target.is_relative_to(root):
        raise ValueError("Folder outside permitted storage")

    return target


def scan_job(source, destination, limit):
    global current_plan

    try:
        cmd = [
            sys.executable, "-u",
            str(Path(ROOT) / "scripts" / "scan.py"),
            str(source),
        ]

        if limit:
            cmd += ["--limit", str(limit)]

        with subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=ROOT,
        ) as process:
            for line in process.stdout:
                line = line.strip()

                if line.startswith("PROGRESS "):
                    _, done, total = line.split()
                    update(done=int(done), total=int(total))
                else:
                    update(message=line)

            if process.wait():
                raise RuntimeError("Photo scan failed")

        update(status="planning", message="Preparing copy plan")

        records = load(
            os.path.join(DATA, "inventory.json"), []
        )

        plan = prepare(records, source, destination, WORK)

        with lock:
            current_plan = plan
            update(
                status="ready",
                plan_id=plan["id"],
                summary=plan["summary"],
                message="Review plan before copying",
            )

    except Exception as e:
        update(status="error", message=str(e))


def copy_job(plan_id):
    try:
        report = apply(plan_id, WORK)
        update(
            status="complete",
            message="Copy and verification completed",
            summary=report["summary"],
        )

    except Exception as e:
        update(status="error", message=str(e))


class Handler(BaseHTTPRequestHandler):

    def log_message(self, *args):
        pass

    def send_json(self, data, status=200):
        body = json.dumps(data).encode()

        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        host = urlparse(
            "//" + self.headers.get("Host", "")
        ).hostname

        allowed = os.environ.get(
            "PHOTO_ALLOWED_HOSTS",
            "localhost,127.0.0.1"
        ).split(",")

        return host in [h.strip() for h in allowed]

    def do_GET(self):
        if not self.valid_host():
            return self.send_json({"error": "Forbidden host"}, 403)

        url = urlparse(self.path)
        query = parse_qs(url.query)

        try:
            if url.path == "/api/state":
                with lock:
                    return self.send_json(dict(state))

            if url.path == "/api/folders":
                kind = query.get("kind", ["source"])[0]

                if kind not in ("source", "destination"):
                    raise ValueError("Unknown storage type")

                root = SOURCES if kind == "source" else DESTINATION
                folder = safe_path(root, query.get("path", [""])[0])

                folders = [
                    str(p.relative_to(root))
                    for p in sorted(folder.iterdir())
                    if p.is_dir()
                    and not p.is_symlink()
                    and not p.name.startswith(".")
                ]

                return self.send_json({
                    "path": str(folder.relative_to(root)),
                    "folders": folders,
                })

            if url.path == "/api/plan":
                offset = max(0, int(query.get("offset", ["0"])[0]))

                with lock:
                    if current_plan is None:
                        return self.send_json({"entries": [], "total": 0})

                    entries = current_plan["entries"]

                    return self.send_json({
                        "entries": entries[offset:offset + 100],
                        "total": len(entries),
                    })

            static = {
                "/": ("offline.html", "text/html"),
                "/offline.js": ("offline.js", "text/javascript"),
                "/offline.css": ("offline.css", "text/css"),
                "/tokens.css": ("tokens.css", "text/css"),
            }

            if url.path in static:
                name, mime = static[url.path]
                body = (DASHBOARD / name).read_bytes()

                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)

            return self.send_json({"error": "Not found"}, 404)

        except Exception as e:
            return self.send_json({"error": str(e)}, 400)

    def do_POST(self):
        global current_plan

        if not self.valid_host():
            return self.send_json({"error": "Forbidden host"}, 403)

        origin = self.headers.get("Origin")

        if origin and origin != "http://" + self.headers["Host"]:
            return self.send_json({"error": "Forbidden origin"}, 403)

        try:
            if self.headers.get_content_type() != "application/json":
                raise ValueError("JSON request required")

            size = int(self.headers.get("Content-Length", 0))

            if not 0 < size <= 65536:
                raise ValueError("Invalid request size")

            body = json.loads(self.rfile.read(size))

            with lock:
                if state["status"] in ("scanning", "planning", "copying"):
                    raise ValueError("Another job is already running")

                if self.path == "/api/scan":
                    source = safe_path(SOURCES, body["source"])
                    dest = safe_path(DESTINATION, body.get("destination", ""))

                    if source == SOURCES or not source.is_dir():
                        raise ValueError("Select a specific source folder")

                    limit = int(body.get("limit", 200))

                    if limit not in (0, 200):
                        raise ValueError("Invalid sample limit")

                    current_plan = None
                    state.clear()

                    update(
                        status="scanning",
                        message="Scanning files",
                        done=0,
                        total=0,
                    )

                    threading.Thread(
                        target=scan_job,
                        args=(source, dest, limit),
                        daemon=True,
                    ).start()

                elif self.path == "/api/approve":
                    plan_id = body.get("plan_id")

                    if (
                        state["status"] != "ready"
                        or current_plan is None
                        or plan_id != current_plan["id"]
                    ):
                        raise ValueError("No matching plan awaiting approval")

                    update(status="copying", message="Copying and verifying")

                    threading.Thread(
                        target=copy_job,
                        args=(plan_id,),
                        daemon=True,
                    ).start()

                else:
                    return self.send_json({"error": "Not found"}, 404)

            return self.send_json({"accepted": True}, 202)

        except Exception as e:
            return self.send_json({"error": str(e)}, 400)


if __name__ == "__main__":
    print(f"Offline PhotoOrganizer: {HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
