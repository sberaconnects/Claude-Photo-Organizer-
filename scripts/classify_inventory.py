"""Persistent local AI classifications."""

import hashlib
from job_control import JobCancelled, check_cancelled
import json
import sqlite3

from pathlib import Path

from rules import destination_folder


def model_signature(model_dir):
    digest = hashlib.sha256()

    files = [
        model_dir / "vision_model_quantized.onnx",
        model_dir / "text_model_quantized.onnx",
        model_dir / "tokenizer.json",
        Path(__file__).with_name("local_classifier.py"),
    ]

    for path in files:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)

    return digest.hexdigest()


def annotate(records, thumbnails, workspace, progress=None, cancelled=None):
    workspace = Path(workspace)
    thumbnails = Path(thumbnails)

    model_dir = workspace / "models" / "clip"

    signature = model_signature(model_dir)

    candidates = [
        record for record in records
        if record.get("kind") == "photo"
        and not record.get("error")
        and "Screenshots" not in destination_folder(record).split("/")
    ]

    classifier = None
    cached = 0
    processed = 0

    db = sqlite3.connect(
        workspace / "classifications.sqlite3"
    )

    try:
        db.execute("PRAGMA journal_mode=WAL")

        db.execute("""
            CREATE TABLE IF NOT EXISTS classifications (
                sha256 TEXT NOT NULL,
                model_version TEXT NOT NULL,
                result TEXT NOT NULL,
                PRIMARY KEY (sha256, model_version)
            )
        """)

        for n, record in enumerate(candidates, 1):
            check_cancelled(cancelled)

            key = (record["sha256"], signature)

            row = db.execute(
                """
                SELECT result FROM classifications
                WHERE sha256 = ? AND model_version = ?
                """,
                key
            ).fetchone()

            if row:
                result = json.loads(row[0])
                cached += 1

            else:
                if classifier is None:
                    from local_classifier import LocalClassifier

                    classifier = LocalClassifier(
                        model_dir,
                        threads=1
                    )

                thumbnail = thumbnails / f'{record["id"]}.jpg'

                result = classifier.classify(thumbnail)

                db.execute(
                    """
                    INSERT OR REPLACE INTO classifications
                    VALUES (?, ?, ?)
                    """,
                    (*key, json.dumps(result))
                )

                processed += 1

            record["classification"] = result

            if n % 25 == 0:
                db.commit()

            if progress and (
                n == 1 or n % 5 == 0 or n == len(candidates)
            ):
                progress(n, len(candidates))

        db.commit()

    except JobCancelled:
        db.commit()
        raise

    finally:
        db.close()

    return {
        "cached": cached,
        "processed": processed
    }
