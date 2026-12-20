"""Password protection for the offline dashboard."""

import base64
import getpass
import hashlib
import hmac
import json
import os
import sys
from pathlib import Path

ITERATIONS = 600_000


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt, ITERATIONS
    )


def create_config(path):
    username = input("Username: ").strip()
    password = getpass.getpass("Password: ")
    confirmation = getpass.getpass("Confirm password: ")

    if not username or ":" in username:
        raise ValueError("Invalid username")

    if password != confirmation:
        raise ValueError("Passwords do not match")

    if len(password) < 8:
        raise ValueError("Use at least 8 characters")

    salt = os.urandom(16)

    config = {
        "username": username,
        "salt": salt.hex(),
        "hash": password_hash(password, salt).hex(),
    }

    fd = os.open(
        path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
    )

    with os.fdopen(fd, "w") as f:
        json.dump(config, f)

    print("Authentication configuration created.")


def load_config(path):
    data = json.loads(Path(path).read_text())

    salt = bytes.fromhex(data["salt"])
    digest = bytes.fromhex(data["hash"])

    if len(salt) != 16 or len(digest) != 32:
        raise ValueError("Invalid authentication configuration")

    return data


def authorized(config, header):
    try:
        scheme, token = header.split(" ", 1)

        if scheme.lower() != "basic":
            return False

        decoded = base64.b64decode(
            token, validate=True
        ).decode("utf-8")

        username, password = decoded.split(":", 1)

        digest = password_hash(
            password, bytes.fromhex(config["salt"])
        )

        return (
            hmac.compare_digest(
                username.encode(), config["username"].encode()
            )
            and hmac.compare_digest(
                digest, bytes.fromhex(config["hash"])
            )
        )

    except (ValueError, TypeError, UnicodeError):
        return False


if __name__ == "__main__":
    create_config(sys.argv[1])
