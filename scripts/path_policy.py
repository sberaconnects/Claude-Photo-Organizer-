"""Folder restrictions for browsing and recursive scanning."""

from pathlib import Path

PROTECTED = {
    "dockerstuff",
    "docker",
    "immich",
    "immich-app-data",
    "nextcloud",
    "db",
    "database",
    "lost+found",
    "$recycle.bin",
    "system volume information",
    "photoauditsources",
    "photoorganiser-output",
    "@eadir",
}

IMMICH_INTERNAL = {
    "upload",
    "library",
    "thumbs",
    "encoded-video",
    "profile",
    "backups",
}


def allowed_parts(parts, *, allow_output=False):
    parts = [str(p).casefold() for p in parts]

    for index, part in enumerate(parts):
        if (
            part.startswith(".")
            or (
                part in PROTECTED
                and not (allow_output and part == "photoorganiser-output")
            )
            or part.endswith(".photoslibrary")
        ):
            return False

        if (
            index > 0
            and parts[index - 1] == "photos"
            and part in IMMICH_INTERNAL
        ):
            return False

    return True


def resolve_folder(root, relative, *, allow_output=False):
    root = Path(root).resolve()
    relative = Path(relative or ".")

    if relative.is_absolute() or not allowed_parts(relative.parts, allow_output=allow_output):
        raise ValueError("Folder access is restricted")

    candidate = root

    for part in relative.parts:
        candidate = candidate / part

        if candidate.is_symlink():
            raise ValueError("Symbolic links are not allowed")

    target = candidate.resolve()

    if not target.is_relative_to(root):
        raise ValueError("Folder outside permitted storage")

    if not allowed_parts(target.relative_to(root).parts, allow_output=allow_output):
        raise ValueError("Folder access is restricted")

    return target
