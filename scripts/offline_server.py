"""Local web API for the offline photo organizer."""

import json
from datetime import datetime, timezone
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from common import DATA, WORK, ROOT, load
from offline_workflow import prepare, apply, save_json
from copy_checkpoint import checkpoint_count, read_failures
from visualization import visual_density, visual_sample, preview_window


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
JOB_STATE = Path(WORK) / "offline-job.json"
decision_condition = threading.Condition(lock)


def log_job_event(snapshot):
    try:
        event = {
            "time": datetime.now(timezone.utc).isoformat(),
            "scan_id": snapshot.get("scan_id"),
            "plan_id": snapshot.get("plan_id"),
            "status": snapshot.get("status"),
            "message": snapshot.get("message"),
            "done": snapshot.get("done"),
            "total": snapshot.get("total"),
            "failed": snapshot.get("failed", 0),
            "pending_error": snapshot.get("pending_error"),
        }

        path = Path(WORK) / "job-events.jsonl"

        fd = os.open(
            path,
            os.O_CREAT | os.O_WRONLY | os.O_APPEND,
            0o600,
        )

        with os.fdopen(fd, "a") as f:
            f.write(json.dumps(event) + "\\n")
            f.flush()
            os.fsync(f.fileno())

    except OSError as error:
        print(f"Job log unavailable: {error}", flush=True)


def update(**values):
    with lock:
        # Persist phase transitions, not every progress update.
        if "status" in values:
            snapshot = dict(state)
            snapshot.update(values)
            save_json(JOB_STATE, snapshot)

        state.update(values)

        if "status" in values or values.get("stop_requested"):
            log_job_event(state)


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



def job_paths(job):
    source = safe_path(SOURCES, job["source"])
    destination = safe_path(DESTINATION, job["destination"])

    if source == SOURCES or not source.is_dir():
        raise ValueError("Saved source is unavailable")

    if DEFAULT_DESTINATION and destination == DESTINATION:
        raise ValueError("Select a writable destination drive")

    if not writable_folder(destination):
        raise ValueError("Saved destination is unavailable")

    if job.get("strategy") not in ("date", "location", "content", "hybrid", "events"):
        raise ValueError("Invalid saved strategy")

    if job.get("limit") not in (0, 200):
        raise ValueError("Invalid saved scan limit")

    return source, destination


def load_saved_plan(job):
    source, destination = job_paths(job)

    plan = json.loads(
        (Path(WORK) / "offline-plan.json").read_text()
    )

    if (
        not job.get("plan_id")
        or plan["id"] != job["plan_id"]
        or Path(plan["source"]) != source
        or Path(plan["destination"]) != destination
        or plan["strategy"] != job["strategy"]
        or not isinstance(plan["entries"], list)
    ):
        raise ValueError("Saved plan does not match the job")

    return plan


def restore_job():
    global current_plan

    if not JOB_STATE.exists():
        return

    try:
        saved = json.loads(JOB_STATE.read_text())

        status = saved["status"]

        if status == "idle":
            state.clear()
            state.update(saved)
            return

        if status not in (
            "ready", "complete", "scanning", "planning",
            "copying", "cancelled", "error", "interrupted",
            "awaiting_decision", "complete_with_errors"
        ):
            raise ValueError("Invalid saved job status")

        job_paths(saved)

        if status in ("scanning", "planning"):
            saved["status"] = "interrupted"
            saved["resume_kind"] = "scan"

        elif status in ("copying", "awaiting_decision"):
            saved["status"] = "interrupted"
            saved["resume_kind"] = "copy"

        if (
            saved["status"] in ("ready", "complete", "complete_with_errors")
            or saved.get("resume_kind") == "copy"
        ):
            current_plan = load_saved_plan(saved)
        else:
            current_plan = None

        saved["stop_requested"] = False
        saved["pending_error"] = None
        saved["pending_action"] = None

        if saved["status"] == "interrupted":
            saved["message"] = (
                "Previous job interrupted. Resume when ready."
            )

        state.clear()
        update(**saved)

        print(
            f"Restored job: {saved['status']}",
            flush=True,
        )

    except Exception as error:
        current_plan = None

        state.clear()
        state.update(
            status="error",
            message=f"Cannot restore saved job: {error}",
            done=0,
            total=0,
        )

        log_job_event(state)
        print(state["message"], flush=True)


def begin_copy(plan_id, visual_limit=192):
    global current_plan

    current_plan = load_saved_plan(state)

    if plan_id != current_plan["id"]:
        raise ValueError("Approval does not match saved plan")

    stop_requested.clear()

    update(
        status="copying",
        resume_kind="copy",
        visual_limit=visual_density(visual_limit),
        stop_requested=False,
        message="Copying and verifying",
        done=0,
        total=len(current_plan["entries"]),
        copied=0,
        verified_skip=0,
        checkpoint_hits=0,
        failed=0,
        skip_file_errors=False,
        pending_error=None,
        pending_action=None,
        rehashed_existing=0,
        copy_targets_verified=0,
        saved_checkpoints=checkpoint_count(
            Path(WORK) / "copy-checkpoints.sqlite3",
            plan_id,
        ),
        verified_sample_ids=[],
    )

    threading.Thread(
        target=copy_job,
        args=(plan_id,),
        daemon=True,
    ).start()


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
                    update(
                        done=int(done),
                        total=int(total),
                        scanned_done=int(done),
                        scanned_total=int(total),
                    )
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

        if strategy in ("content", "hybrid") or (
            strategy == "events"
            and os.environ.get("PHOTO_EVENTS_AI", "0") == "1"
        ):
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

        update(message="Checking destination for existing photos")

        def destination_progress(checked, hashed, cached):
            update(
                message=(
                    f"Destination duplicates: {checked:,} checked, "
                    f"{hashed:,} hashed, {cached:,} cached"
                )
            )

        plan = prepare(
            records, source, destination, WORK,
            strategy=strategy,
            cancelled=stop_requested.is_set,
            destination_progress=destination_progress,
        )

        with lock:
            check_cancelled(stop_requested.is_set)
            current_plan = plan
            update(
                status="ready",
                resume_kind=None,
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


def wait_for_file_decision(entry, error, attempts):
    with decision_condition:

        if stop_requested.is_set():
            return "stop"

        if state.get("skip_file_errors"):
            return "skip"

        pending = {
            "token": uuid4().hex,
            "entry_id": entry["id"],
            "source": entry["source"],
            "target": entry["target"],
            "error": str(error),
            "attempts": attempts,
        }

        update(
            status="awaiting_decision",
            resume_kind="copy",
            pending_error=pending,
            pending_action=None,
            message="A file needs your decision",
        )

        while (
            not stop_requested.is_set()
            and state.get("pending_action") is None
        ):
            decision_condition.wait(timeout=0.5)

        action = (
            "stop"
            if stop_requested.is_set()
            else state["pending_action"]
        )

        skip_all = action == "skip_all"

        if action == "stop":
            stop_requested.set()

        update(
            status="copying",
            pending_error=None,
            pending_action=None,
            skip_file_errors=(
                state.get("skip_file_errors", False) or skip_all
            ),
            stop_requested=stop_requested.is_set(),
            message=(
                "Stopping safely..."
                if action == "stop"
                else f"File decision: {action}"
            ),
        )

        return "skip" if skip_all else action


def copy_job(plan_id):
    try:
        entries = current_plan["entries"]
        sample_ids = {
            entry["id"]
            for entry in visual_sample(
                entries, state.get("visual_limit", 192)
            )
        }

        def progress(entry, done, total):
            with lock:
                state["done"] = done
                state["total"] = total

                if entry["result"] == "failed":
                    state["failed"] += 1
                    state["last_file_error"] = entry.get("error")
                    return

                if entry["status"] == "copy":
                    state["copy_targets_verified"] += 1

                if entry["result"] == "copied":
                    state["copied"] += 1
                else:
                    state["verified_skip"] += 1

                    if entry.get("checkpoint_reused"):
                        state["checkpoint_hits"] += 1
                    else:
                        state["rehashed_existing"] += 1

                if entry["id"] in sample_ids:
                    state["verified_sample_ids"].append(entry["id"])

        report = apply(
            plan_id, WORK,
            progress=progress,
            cancelled=stop_requested.is_set,
            on_file_error=wait_for_file_decision,
        )
        update(
            status=report["status"],
            resume_kind=None if report["status"] == "complete" else "copy",
            message=(
                "Copy and verification completed"
                if report["status"] == "complete"
                else (
                    f"Completed with {report['failed']} file errors"
                    if report["status"] == "complete_with_errors"
                    else f"Stopped safely. {report['verified']} files verified."
                )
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

                    done = int(state.get("scanned_done", 0))
                    limit = visual_density(query.get("limit", [192])[0])

                    return self.send_json({
                        "id": state.get("scan_id"),
                        "done": done,
                        "total": state.get("scanned_total", 0),
                        "items": list(range(max(0, done - limit), done)),
                    })

            if url.path.startswith("/api/live-thumb/"):
                with lock:
                    scan_id = query.get("scan", [""])[0]

                    if not scan_id or scan_id != state.get("scan_id"):
                        return self.send_json({"error": "Old scan"}, 404)

                    item_id = int(url.path.rsplit("/", 1)[-1])

                    if not 0 <= item_id < state.get("scanned_done", 0):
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

            if url.path == "/api/failures":
                with lock:
                    if (
                        current_plan is None
                        or query.get("plan", [""])[0] != current_plan["id"]
                    ):
                        return self.send_json(
                            {"error": "No matching plan"}, 404
                        )

                    plan_id = current_plan["id"]

                    failures = read_failures(
                        Path(WORK) / "copy-checkpoints.sqlite3",
                        plan_id,
                    )

                    entries = {
                        entry["id"]: entry
                        for entry in current_plan["entries"]
                    }

                    report = []

                    for failure in failures:
                        entry = entries.get(failure["entry_id"])

                        if entry is not None:
                            report.append({
                                **entry,
                                **failure,
                            })

                    return self.send_json({
                        "id": plan_id,
                        "failed": len(report),
                        "entries": report,
                    })

            if url.path == "/api/visualization":
                with lock:
                    if current_plan is None:
                        return self.send_json({
                            "id": None,
                            "items": [],
                            "groups": {},
                            "total": 0,
                            "next_offset": 0,
                        })

                    entries = current_plan["entries"]

                    def group(entry):
                        if entry["status"] == "duplicate":
                            return "Duplicates"
                        return Path(entry["target"]).parent.as_posix()

                    if "_visual_groups" not in current_plan:
                        groups = {}

                        for entry in entries:
                            name = group(entry)
                            groups[name] = groups.get(name, 0) + 1

                        current_plan["_visual_groups"] = groups

                    mode = query.get("mode", ["preview"])[0]

                    if mode == "copy":
                        sample = visual_sample(
                            entries,
                            state.get("visual_limit", 192),
                        )
                        next_offset = 0

                    elif mode == "preview":
                        sample, next_offset = preview_window(
                            entries,
                            query.get("limit", [192])[0],
                            query.get("offset", [0])[0],
                        )

                    else:
                        raise ValueError("Invalid visualization mode")

                    return self.send_json({
                        "id": current_plan["id"],
                        "groups": current_plan["_visual_groups"],
                        "total": len(entries),
                        "next_offset": next_offset,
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

                    if "_visual_ids" not in current_plan:
                        current_plan["_visual_ids"] = {
                            entry["id"]
                            for entry in current_plan["entries"]
                        }

                    if item_id not in current_plan["_visual_ids"]:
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
                if self.path == "/api/error-action":
                    pending = state.get("pending_error") or {}

                    if (
                        state["status"] != "awaiting_decision"
                        or body.get("scan_id") != state.get("scan_id")
                        or body.get("plan_id") != state.get("plan_id")
                        or body.get("token") != pending.get("token")
                        or state.get("pending_action") is not None
                    ):
                        raise ValueError("No matching pending file decision")

                    action = body.get("action")

                    if action not in (
                        "retry", "skip", "skip_all", "stop"
                    ):
                        raise ValueError("Invalid file decision")

                    state["pending_action"] = action
                    decision_condition.notify_all()

                    return self.send_json({"accepted": True}, 202)

                if self.path == "/api/stop":

                    if state["status"] not in (
                        "scanning", "planning", "copying", "awaiting_decision"
                    ):
                        raise ValueError("No active job to stop")

                    if body.get("scan_id") != state.get("scan_id"):
                        raise ValueError("Job no longer matches")

                    stop_requested.set()
                    decision_condition.notify_all()
                    terminate_scan()

                    update(
                        stop_requested=True,
                        message="Stopping safely..."
                    )

                    return self.send_json({"accepted": True}, 202)

                if state["status"] in (
                    "scanning", "planning", "copying", "awaiting_decision"
                ):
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

                    if strategy not in ("date", "location", "content", "hybrid", "events"):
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
                        resume_kind="scan",
                        scan_id=uuid4().hex,
                        scanned_done=0,
                        scanned_total=0,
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

                elif self.path == "/api/resume":
                    if (
                        state["status"] not in (
                            "interrupted", "cancelled", "error",
                            "complete_with_errors"
                        )
                        or body.get("scan_id") != state.get("scan_id")
                    ):
                        raise ValueError("No matching interrupted job")

                    source, destination = job_paths(state)
                    kind = state.get("resume_kind")

                    if kind == "scan":
                        current_plan = None
                        stop_requested.clear()

                        limit = state["limit"]
                        strategy = state["strategy"]

                        update(
                            status="scanning",
                            resume_kind="scan",
                            scan_id=uuid4().hex,
                            scanned_done=0,
                            scanned_total=0,
                            plan_id=None,
                            summary=None,
                            done=0,
                            total=0,
                            stop_requested=False,
                            message="Resuming scan using cached results",
                        )

                        threading.Thread(
                            target=scan_job,
                            args=(source, destination, limit, strategy),
                            daemon=True,
                        ).start()

                    elif kind == "copy":
                        begin_copy(
                            state["plan_id"],
                            body.get("visual_limit", 192),
                        )

                    else:
                        raise ValueError("Job cannot be resumed")

                elif self.path == "/api/approve":
                    plan_id = body.get("plan_id")

                    if (
                        state["status"] != "ready"
                        or current_plan is None
                        or plan_id != current_plan["id"]
                    ):
                        raise ValueError("No matching plan awaiting approval")

                    begin_copy(
                        plan_id,
                        body.get("visual_limit", 192),
                    )

                else:
                    return self.send_json({"error": "Not found"}, 404)

            return self.send_json({"accepted": True}, 202)

        except Exception as e:
            return self.send_json({"error": str(e)}, 400)


if __name__ == "__main__":
    restore_job()
    print(f"Offline PhotoOrganizer: {HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
