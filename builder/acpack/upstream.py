# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""UPSTREAM-LINKS.json: every upstream file a pack uses, pinned to a commit with its Git blob id and SHA-256.

Input is a pin spec, written by an importer (or by hand):

    {
      "pack": "C172P",
      "upstreams": [{
        "name": "c172p",
        "repo": "https://github.com/c172p-team/c172p",
        "dir": "path/to/a/local/clone",      # optional: or given as --clone c172p=DIR
        "commit": "66ae50b...",              # optional: the clone's HEAD otherwise
        "license": "GPL-2.0-or-later",
        "paths": ["Models/c172-common.ac", "Sounds/*.wav"],
        "files": {                           # optional per-file license, author and source
          "Sounds/stall.wav": {"license": "LicenseRef-CC-BY", "author": "Morsule", "source": "https://..."}
        }
      }]
    }

Paths are Git paths at the pinned commit, with fnmatch patterns. File bytes are read from Git's object store, not the
working tree, so line-ending conversion on checkout never changes a hash.
"""

import fnmatch
import json
import subprocess
from pathlib import Path

from . import FORMAT_VERSION
from .hashing import git_blob_id, sha256_bytes

_FILE_INFO_KEYS = ("license", "author", "source", "licenseNote")


class PinError(ValueError):
    pass


def _git(repo_dir: Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True)
    if result.returncode != 0:
        raise PinError(f"git {' '.join(args)} failed in {repo_dir}: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def _tree_listing(repo_dir: Path, commit: str) -> dict:
    """Every blob at the commit: path -> blob id. Doesn't fetch blob contents, so it is cheap in a blobless clone."""
    listing = {}
    for line in _git(repo_dir, "ls-tree", "-r", "-z", commit).split(b"\0"):
        if not line:
            continue
        meta, path = line.split(b"\t", 1)
        _mode, kind, oid = meta.split(b" ")
        if kind == b"blob":
            listing[path.decode("utf-8")] = oid.decode("ascii")
    return listing


def _select(listing: dict, patterns) -> list:
    selected = set()
    for pattern in patterns:
        matches = fnmatch.filter(listing.keys(), pattern)
        if not matches:
            raise PinError(f"no upstream file matches {pattern!r}")
        selected.update(matches)
    return sorted(selected)


def pin_upstream(entry: dict) -> dict:
    if not entry.get("dir"):
        raise PinError(f"{entry['name']}: no local clone given (spec \"dir\" or --clone {entry['name']}=DIR)")
    repo_dir = Path(entry["dir"])
    commit = _git(repo_dir, "rev-parse", "--verify", (entry.get("commit") or "HEAD") + "^{commit}").decode().strip()
    tree = _git(repo_dir, "rev-parse", commit + "^{tree}").decode().strip()
    listing = _tree_listing(repo_dir, commit)
    overrides = entry.get("files", {})
    unknown = set(overrides) - set(listing)
    if unknown:
        raise PinError(f"per-file info for paths not in the upstream: {sorted(unknown)}")

    files = []
    for path in _select(listing, entry["paths"]):
        data = _git(repo_dir, "cat-file", "blob", f"{commit}:{path}")
        blob = git_blob_id(data)
        if blob != listing[path]:
            raise PinError(f"{path}: blob id {blob} doesn't match Git's {listing[path]}")
        record = {"path": path, "blob": blob, "sha256": sha256_bytes(data), "size": len(data)}
        record.update({key: value for key, value in overrides.get(path, {}).items() if key in _FILE_INFO_KEYS})
        files.append(record)

    return {
        "name": entry["name"],
        "repo": entry["repo"],
        "commit": commit,
        "tree": tree,
        "license": entry["license"],
        "files": files,
    }


def build_upstream_links(spec: dict) -> dict:
    from .ids import require_pack_id
    return {
        "formatVersion": FORMAT_VERSION,
        "pack": require_pack_id(spec.get("pack"), "the pin spec's pack"),
        "upstreams": [pin_upstream(entry) for entry in spec["upstreams"]],
    }


def file_licenses(links: dict):
    """(path, license) of every pinned file: its own license, or its upstream's."""
    for upstream in links["upstreams"]:
        for record in upstream["files"]:
            yield record["path"], record.get("license", upstream["license"])


def write_json(data: dict, path: Path) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
