# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""SERVED.json: every file served from the CDN, with its size and SHA-256.

The input is the staging folder mirrored to the CDN, laid out as formats.md §2 describes:
<type>/<packId>/<version>/<file>. Anything else in the folder is refused, so SERVED.json can't miss a file.
"""

from pathlib import Path

from . import FORMAT_VERSION
from .hashing import sha256_file
from .ids import is_pack_id

PACK_TYPES = ("aircraft", "airport")


class ServedError(ValueError):
    pass


def build_served(root: Path, release: str) -> dict:
    root = Path(root)
    files = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        relative = path.relative_to(root).as_posix()
        parts = relative.split("/")
        if len(parts) < 4 or parts[0] not in PACK_TYPES:
            raise ServedError(f"{relative}: not under <type>/<packId>/<version>/ (types: {', '.join(PACK_TYPES)})")
        if not is_pack_id(parts[1]):
            raise ServedError(f"{relative}: {parts[1]!r} is not a pack id (letters, digits and _, starting with a letter)")
        files.append({
            "path": relative,
            "size": path.stat().st_size,
            "sha256": sha256_file(path),
            "type": parts[0],
            "pack": parts[1],
            "version": parts[2],
        })
    if not files:
        raise ServedError(f"nothing to serve under {root}")
    return {"formatVersion": FORMAT_VERSION, "release": release, "files": files}
