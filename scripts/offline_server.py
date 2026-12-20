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


from auth import load_config, authorized

AUTH_FILE = os.environ.get("PHOTO_AUTH_FILE")
AUTH = load_config(AUTH_FILE) if AUTH_FILE else None

PORT = int(os.environ.get("PORT", "8765"))
HOST = os.environ.get("HOST", "127.0.0.1")

SOURCES = Path(os.environ["PHOTO_SOURCE_ROOT"]).resolve(strict=True)
DESTINATION = Path(os.environ["PHOTO_DEST_ROOT"]).resolve(strict=True)
DEFAULT_DESTINATION = os.environ.get("PHOTO_DEFAULT_DESTINATION", "")

from pc_upload import UploadStore
from source_paths import normalize_source
from common import IMG, VID
from uuid import uuid4
import signal
from job_control import JobCancelled, check_cancelled

UPLOAD_ROOT = os.environ.get("PHOTO_UPLOAD_ROOT")
UPLOADS = UploadStore(UPLOAD_ROOT) if UPLOAD_ROOT else None

if UPLOADS and (
    UPLOADS.root == SOURCES
    or not UPLOADS.root.is_relative_to(SOURCES)
):
    raise ValueError("Invalid upload storage")

DASHBOARD = Path(ROOT) / "dashboard"

lock = threading.RLock()
state = {
    "status": "idle",
    "message": "",
    "done": 0,
    "total": 0,
}
current_plan = None
stop_requested = threading.Event()
scan_process = None


def update(**values):
    with lock:
        state.update(values)


from path_policy import allowed_parts, resolve_folder


def safe_path(root, relative):
    return resolve_folder(
        root,
        relative,
        allow_output=(root == DESTINATION)
    )


def writable_folder(path):
    try:
        return (
            path.is_dir()
            and not (os.statvfs(path).f_flag & os.ST_RDONLY)
            and os.access(path, os.W_OK)
        )
    except OSError:
        return False


if DEFAULT_DESTINATION:
    default_folder = safe_path(DESTINATION, DEFAULT_DESTINATION)

    if not default_folder.is_dir() or not os.access(default_folder, os.W_OK):
        raise RuntimeError("Default destination is not writable")



def terminate_scan():
    if scan_process is not None and scan_process.poll() is None:
        try:
            os.killpg(scan_process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def scan_job(source, destination, limit, strategy="date"):
    global current_plan, scan_process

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
            start_new_session=True,
        ) as process:

            with lock:
                scan_process = process

                if stop_requested.is_set():
                    terminate_scan()

            for line in process.stdout:
                line = line.strip()

                if line.startswith("PROGRESS "):
                    _, done, total = line.split()
                    update(done=int(done), total=int(total))
                else:
                    update(message=line)

            exit_code = process.wait()

            with lock:
                scan_process = None

            check_cancelled(stop_requested.is_set)

            if exit_code:
                raise RuntimeError("Photo scan failed")

        update(
            status="planning",
            message=f"Preparing {strategy}-based organization plan"
        )

        records = load(
            os.path.join(DATA, "inventory.json"), []
        )

        if strategy in ("content", "hybrid"):
            from classify_inventory import annotate

            update(message="Classifying photos with local AI")

            def ai_progress(done, total):
                update(
                    done=done,
                    total=total,
                    message=f"AI classification: {done}/{total}"
                )

            ai_stats = annotate(
                records,
                Path(DATA) / "thumbs",
                WORK,
                progress=ai_progress,
                cancelled=stop_requested.is_set
            )

            update(
                done=len(records),
                total=len(records),
                message=(
                    f"AI classification complete: "
                    f"{ai_stats['processed']} new, "
                    f"{ai_stats['cached']} cached"
                )
            )

        check_cancelled(stop_requested.is_set)

        plan = prepare(
            records, source, destination, WORK,
            strategy=strategy,
            cancelled=stop_requested.is_set
        )

        with lock:
            check_cancelled(stop_requested.is_set)
            current_plan = plan
            update(
                status="ready",
                plan_id=plan["id"],
                summary=plan["summary"],
                message="Review plan before copying",
            )

    except JobCancelled:
        with lock:
            current_plan = None
            update(
                status="cancelled",
                message="Job stopped. Original files preserved.",
                plan_id=None
            )

    except Exception as e:
        update(status="error", message=str(e))

    finally:
        with lock:
            scan_process = None


def copy_job(plan_id):
    try:
        entries = current_plan["entries"]
        step = max(1, (len(entries) + 95) // 96)

        sample_ids = {
            entry["id"] for entry in entries[::step][:96]
        }

        def progress(entry, done, total):
            with lock:
                state["done"] = done
                state["total"] = total

                if entry["result"] == "copied":
                    state["copied"] += 1
                else:
                    state["verified_skip"] += 1

                if entry["id"] in sample_ids:
                    state["verified_sample_ids"].append(entry["id"])

        report = apply(
            plan_id, WORK,
            progress=progress,
            cancelled=stop_requested.is_set
        )
        update(
            status=report["status"],
            message=(
                "Copy and verification completed"
                if report["status"] == "complete"
                else f"Stopped safely. {report['processed']} files verified."
            ),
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

    def require_auth(self):
        if AUTH is None:
            return True

        if authorized(AUTH, self.headers.get("Authorization", "")):
            return True

        self.send_response(401)
        self.send_header(
            "WWW-Authenticate",
            'Basic realm="PhotoOrganizer"'
        )
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return False

    def do_GET(self):
        if not self.valid_host():
            return self.send_json({"error": "Forbidden host"}, 403)

        if not self.require_auth():
            return

        url = urlparse(self.path)
        query = parse_qs(url.query)

        try:
            if url.path == "/api/state":
                with lock:
                    return self.send_json(dict(state, default_destination=DEFAULT_DESTINATION))

            if url.path == "/api/folders":
                kind = query.get("kind", ["source"])[0]

                if kind not in ("source", "destination"):
                    raise ValueError("Unknown storage type")

                root = SOURCES if kind == "source" else DESTINATION
                requested = query.get("path", [""])[0]

                if kind == "source":
                    requested = normalize_source(SOURCES, requested)

                folder = safe_path(root, requested)

                media = []

                if kind == "source":
                    for entry in folder.iterdir():
                        if (
                            not entry.name.startswith(".")
                            and entry.suffix.lower() in IMG | VID
                            and not entry.is_symlink()
                            and entry.is_file()
                        ):
                            media.append(entry.name)

                            if len(media) >= 51:
                                break

                folders = [
                    str(p.relative_to(root))
                    for p in sorted(folder.iterdir())
                    if p.is_dir()
                    and not p.is_symlink()
                    and allowed_parts(
                        p.relative_to(root).parts,
                        allow_output=(kind == "destination")
                    )
                ]

                return self.send_json({
                    "path": str(folder.relative_to(root)),
                    "folders": folders,
                    "writable": writable_folder(folder),
                    "folder_access": {
                        name: writable_folder(root / name)
                        for name in folders
                    } if kind == "destination" else {},
                    "media": sorted(media[:50]),
                    "more_media": len(media) > 50,
                })

            if url.path == "/api/live-visualization":
                with lock:
                    if state["status"] not in ("scanning", "planning"):
                        return self.send_json({"id": None, "items": []})

                    done = int(state.get("done", 0))

                    return self.send_json({
                        "id": state.get("scan_id"),
                        "done": done,
                        "total": state.get("total", 0),
                        "items": list(range(min(done, 96))),
                    })

            if url.path.startswith("/api/live-thumb/"):
                with lock:
                    scan_id = query.get("scan", [""])[0]

                    if not scan_id or scan_id != state.get("scan_id"):
                        return self.send_json({"error": "Old scan"}, 404)

                    item_id = int(url.path.rsplit("/", 1)[-1])

                    if not 0 <= item_id < min(state.get("done", 0), 96):
                        return self.send_json({"error": "Not found"}, 404)

                    thumbnail = Path(DATA) / "mini" / f"{item_id}.jpg"

                    if not thumbnail.is_file() or thumbnail.is_symlink():
                        return self.send_json({"error": "Not found"}, 404)

                    body = thumbnail.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)

            if url.path == "/api/visualization":
                with lock:
                    if current_plan is None:
                        return self.send_json({
                            "items": [], "groups": {}
                        })

                    entries = current_plan["entries"]
                    groups = {}

                    def group(entry):
                        if entry["status"] == "duplicate":
                            return "Duplicates"
                        return Path(entry["target"]).parent.as_posix()

                    for entry in entries:
                        name = group(entry)
                        groups[name] = groups.get(name, 0) + 1

                    # At most 96 thumbnails spread across the library.
                    step = max(1, (len(entries) + 95) // 96)
                    sample = entries[::step][:96]

                    return self.send_json({
                        "id": current_plan["id"],
                        "groups": groups,
                        "items": [
                            {
                                "id": entry["id"],
                                "group": group(entry),
                            }
                            for entry in sample
                        ],
                    })

            if url.path.startswith("/api/thumb/"):
                with lock:
                    if current_plan is None:
                        return self.send_json({"error": "No plan"}, 404)

                    requested_plan = query.get("plan", [""])[0]

                    if requested_plan != current_plan["id"]:
                        return self.send_json({"error": "Old plan"}, 404)

                    item_id = int(url.path.rsplit("/", 1)[-1])

                    entries = current_plan["entries"]
                    step = max(1, (len(entries) + 95) // 96)

                    allowed = {
                        entry["id"]
                        for entry in entries[::step][:96]
                    }

                    if item_id not in allowed:
                        return self.send_json({"error": "Not found"}, 404)

                    thumbnail = Path(DATA) / "mini" / f"{item_id}.jpg"

                    if not thumbnail.is_file() or thumbnail.is_symlink():
                        return self.send_json({"error": "Not found"}, 404)

                    body = thumbnail.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)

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

        if not self.require_auth():
            return

        origin = self.headers.get("Origin")

        if origin and origin != "http://" + self.headers["Host"]:
            return self.send_json({"error": "Forbidden origin"}, 403)

        try:
            url = urlparse(self.path)

            if url.path.startswith("/api/upload/"):
                if UPLOADS is None or AUTH is None:
                    raise ValueError("Authenticated uploads are disabled")

            if url.path == "/api/upload/file":
                if self.headers.get_content_type() != "application/octet-stream":
                    raise ValueError("Invalid upload content type")

                query = parse_qs(url.query)
                size = int(self.headers.get("Content-Length", 0))

                self.connection.settimeout(30)

                result = UPLOADS.receive(
                    query["id"][0],
                    query["path"][0],
                    size,
                    self.rfile,
                )

                return self.send_json(result)

            if self.headers.get_content_type() != "application/json":
                raise ValueError("JSON request required")

            size = int(self.headers.get("Content-Length", 0))

            if not 0 < size <= 65536:
                raise ValueError("Invalid request size")

            body = json.loads(self.rfile.read(size))

            with lock:
                if self.path == "/api/stop":

                    if state["status"] not in ("scanning", "planning", "copying"):
                        raise ValueError("No active job to stop")

                    if body.get("scan_id") != state.get("scan_id"):
                        raise ValueError("Job no longer matches")

                    stop_requested.set()
                    terminate_scan()

                    update(
                        stop_requested=True,
                        message="Stopping safely..."
                    )

                    return self.send_json({"accepted": True}, 202)

                if state["status"] in ("scanning", "planning", "copying"):
                    raise ValueError("Another job is already running")

                if self.path == "/api/upload/start":
                    upload_id = UPLOADS.begin(
                        body["count"], body["size"]
                    )
                    return self.send_json({"id": upload_id})

                elif self.path == "/api/upload/finish":
                    folder = UPLOADS.finish(body["id"])
                    return self.send_json({
                        "source": str(folder.relative_to(SOURCES))
                    })

                elif self.path == "/api/upload/cancel":
                    UPLOADS.cancel(body["id"])
                    return self.send_json({"cancelled": True})

                if UPLOADS and UPLOADS.active:
                    raise ValueError("Wait for the upload to finish")

                if self.path == "/api/reset":
                    current_plan = None
                    state.clear()

                    update(
                        status="idle",
                        message="",
                        done=0,
                        total=0,
                    )

                    return self.send_json({"reset": True})

                if self.path == "/api/scan":
                    if state["status"] != "idle":
                        raise ValueError("Start a new job before scanning again")

                    source = safe_path(
                        SOURCES,
                        normalize_source(SOURCES, body["source"])
                    )
                    dest = safe_path(
                        DESTINATION,
                        body.get("destination") or DEFAULT_DESTINATION
                    )

                    if DEFAULT_DESTINATION and dest == DESTINATION:
                        raise ValueError("Select a destination drive")

                    if not writable_folder(dest):
                        raise ValueError("Destination is unavailable or not writable")

                    strategy = body.get("strategy", "date")

                    if strategy not in ("date", "location", "content", "hybrid"):
                        raise ValueError("Unsupported organization strategy")

                    if source == SOURCES or not source.is_dir():
                        raise ValueError("Select a specific source folder")

                    limit = int(body.get("limit", 0))

                    if limit not in (0, 200):
                        raise ValueError("Invalid sample limit")

                    current_plan = None
                    stop_requested.clear()
                    state.clear()

                    update(
                        status="scanning",
                        scan_id=uuid4().hex,
                        source=str(source.relative_to(SOURCES)),
                        destination=str(dest.relative_to(DESTINATION)),
                        strategy=strategy,
                        limit=limit,
                        message="Scanning files",
                        done=0,
                        total=0,
                    )

                    threading.Thread(
                        target=scan_job,
                        args=(source, dest, limit, strategy),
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

                    update(
                        status="copying",
                        message="Copying and verifying",
                        done=0,
                        total=len(current_plan["entries"]),
                        copied=0,
                        verified_skip=0,
                        verified_sample_ids=[],
                    )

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
