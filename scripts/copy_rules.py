"""Safely execute an approved rule-based organization plan."""

import os
import errno
import time
import shutil
import tempfile

from pathlib import Path

from plan_rules import file_hash
from scan_cache import file_identity



MAX_COPY_ATTEMPTS = 3

RETRYABLE_ERRNOS = {
    errno.EAGAIN,
    errno.EINTR,
    errno.ETIMEDOUT,
    errno.EIO,
    errno.ESTALE,
}


class FileVerificationError(RuntimeError):

    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = retryable


def execute_entry(entry, source_root, destination, checkpoint):
    source = Path(entry["source"]).resolve(strict=True)
    target = destination / entry["target"]
    digest = entry["sha256"]

    if entry["status"] not in (
        "copy", "duplicate", "already_present"
    ):
        raise ValueError("Unknown plan operation")

    if not source.is_relative_to(source_root):
        raise ValueError("Source outside permitted folder")

    if not source.is_file():
        raise ValueError(f"Invalid source: {source}")

    if not target.resolve().is_relative_to(destination):
        raise ValueError("Target outside destination")

    if target.is_symlink():
        raise ValueError(f"Symbolic link at destination: {target}")

    source_before = file_identity(source)

    target_before = (
        file_identity(target)
        if target.is_file()
        else None
    )

    reused = bool(
        checkpoint
        and checkpoint.matches(
            entry, source_before, target_before
        )
    )

    temporary_identity = None

    if reused:
        result = "verified_skip"

    elif (
        entry["status"] in ("duplicate", "already_present")
        or target.exists()
    ):
        if file_hash(source) != digest:
            raise FileVerificationError(f"Source changed: {source}")

        if (
            not target.is_file()
            or file_hash(target) != digest
        ):
            raise FileVerificationError(
                f"Retained copy failed verification: {target}"
            )

        result = "verified_skip"

    else:
        target.parent.mkdir(parents=True, exist_ok=True)

        fd, temporary = tempfile.mkstemp(
            prefix=".photoorganizer-",
            dir=target.parent,
        )
        os.close(fd)

        try:
            shutil.copy2(source, temporary)

            before_hash = file_identity(temporary)

            if file_hash(temporary) != digest:
                if file_hash(source) != digest:
                    raise FileVerificationError(
                        f"Source checksum changed since scanning: {source}"
                    )

                raise FileVerificationError(
                    f"Temporary copy checksum mismatch: {source}",
                    retryable=True,
                )

            temporary_identity = file_identity(temporary)

            if before_hash != temporary_identity:
                raise FileVerificationError(
                    f"Temporary copy changed: {source}"
                )

            with open(temporary, "rb") as f:
                os.fsync(f.fileno())

            # Publish without overwriting existing files.
            os.link(temporary, target)

        finally:
            os.unlink(temporary)

        result = "copied"

    source_after = file_identity(source)
    target_after = file_identity(target)

    if source_before != source_after:
        raise FileVerificationError(
            f"Source changed during verification: {source}"
        )

    if result == "verified_skip":
        if target_before != target_after:
            raise FileVerificationError(
                f"Destination changed during verification: {target}"
            )

    elif temporary_identity[1:5] != target_after[1:5]:
        raise FileVerificationError(
            f"Published copy changed: {target}"
        )

    if checkpoint and not reused:
        checkpoint.remember(
            entry,
            source_after,
            target_after,
        )

    return {
        **entry,
        "result": result,
        "checkpoint_reused": reused,
    }


def process_entry(
    entry,
    source_root,
    destination,
    checkpoint=None,
    cancelled=None,
    continue_on_error=False,
    on_file_error=None,
):
    attempt = 0

    while True:
        if cancelled and cancelled():
            return None

        attempt += 1

        try:
            return execute_entry(
                entry, source_root, destination, checkpoint
            )

        except FileVerificationError as error:
            if error.retryable and attempt < MAX_COPY_ATTEMPTS:
                time.sleep(0.5 * attempt)
                continue

            if checkpoint:
                checkpoint.record_failure(entry, error, attempt)

            if continue_on_error:
                action = "skip"

            elif on_file_error:
                action = on_file_error(entry, error, attempt)

            else:
                raise

            if action == "retry":
                attempt = 0
                continue

            if action == "stop":
                return None

            if action != "skip":
                raise ValueError("Invalid error recovery action")

            return {
                **entry,
                "result": "failed",
                "checkpoint_reused": False,
                "error": str(error),
                "attempts": attempt,
            }

        except OSError as error:
            retryable = (
                error.errno in RETRYABLE_ERRNOS
                or isinstance(error, FileExistsError)
            )

            if retryable and attempt < MAX_COPY_ATTEMPTS:
                time.sleep(0.5 * attempt)
                continue

            if checkpoint:
                checkpoint.record_failure(entry, error, attempt)

            # Persistent storage failures remain fatal.
            raise


def execute_plan(
    plan,
    source_root,
    destination,
    progress=None,
    cancelled=None,
    checkpoint=None,
    continue_on_error=False,
    on_file_error=None,
):
    source_root = Path(source_root).resolve(strict=True)
    destination = Path(destination).resolve()

    if (
        destination.is_relative_to(source_root)
        or source_root.is_relative_to(destination)
    ):
        raise ValueError("Source and destination must not overlap")

    destination.mkdir(parents=True, exist_ok=True)

    results = []

    for index, entry in enumerate(plan, 1):

        if cancelled and cancelled():
            break

        result = process_entry(
            entry,
            source_root,
            destination,
            checkpoint=checkpoint,
            cancelled=cancelled,
            continue_on_error=continue_on_error,
            on_file_error=on_file_error,
        )

        if result is None:
            break

        results.append(result)

        if progress:
            progress(results[-1], index, len(plan))

        if index % 25 == 0 or index == len(plan):
            print(
                f"PROGRESS {index} {len(plan)}",
                flush=True,
            )

    return results
