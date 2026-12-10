# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Hashes used by the manifests: SHA-256 of a file's bytes, and Git's blob id."""

import hashlib
from pathlib import Path

_CHUNK = 1 << 20


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_blob_id(data: bytes) -> str:
    """The SHA-1 Git gives these bytes as a blob ("blob <size>\\0" + content)."""
    header = b"blob %d\0" % len(data)
    return hashlib.sha1(header + data).hexdigest()
