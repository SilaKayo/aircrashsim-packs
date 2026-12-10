# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""NOTICE.md for a pack: its license, the upstream and its authors, our changes with their dates, every file under
another license with its credit, and the link to the corresponding source.

Input is the pack info, written alongside the scene:

    {
      "id": "C172P",
      "title": "Cessna 172P",
      "authors": {"c172p": ["David Megginson", "Gilberto Agostinho", ...]},
      "changes": [{"date": "2026-12-10", "change": "Converted to glTF and our rig, flight model and sound formats"}],
      "ownFiles": [{"path": "sounds/flaps_motor.wav", "license": "LicenseRef-KayoGames"}],
      "source": "https://github.com/SilaKayo/aircrashsim-packs/releases/tag/..."
    }

and the pack's UPSTREAM-LINKS.json.
"""

from . import licenses
from .upstream import file_licenses

PUBLISHER = "Kayo Games"
GAME = "Simulated Air Crash"


def pack_license(info: dict, links: dict) -> str:
    ids = [license_id for _path, license_id in file_licenses(links)]
    ids += [record["license"] for record in info.get("ownFiles", [])]
    return licenses.combine(ids)


def _credit(record: dict, license_id: str) -> str:
    parts = [f"`{record['path']}`", license_id]
    if record.get("author"):
        parts.append(f"by {record['author']}")
    if record.get("source"):
        parts.append(f"<{record['source']}>")
    line = "- " + ", ".join(parts)
    if record.get("licenseNote"):
        line += f" ({record['licenseNote']})"
    return line


def render_notice(info: dict, links: dict, license_id: str = None, pack_files: dict = None) -> str:
    """license_id: the pack's, when the builder has combined it from every file (default: from the upstream files and
    ownFiles). pack_files: {path: {"license", "author", "source", "licenseNote"}} of the files the scene's exporter
    wrote; those under a license other than the pack's are credited with the others."""
    license_id = license_id or pack_license(info, links)
    upstreams = (links or {}).get("upstreams", [])
    changes = info.get("changes", [])
    if not changes:
        raise ValueError("a pack's NOTICE lists our changes with their dates; none given")
    first_year = min(change["date"][:4] for change in changes)
    last_year = max(change["date"][:4] for change in changes)
    years = first_year if first_year == last_year else f"{first_year}-{last_year}"

    lines = [
        f"# {info['title']} ({info['id']})",
        "",
        f"An aircraft pack for {GAME}, published by {PUBLISHER}.",
        "",
        f"This pack as a whole is licensed under **{license_id}** (see COPYING). Files listed under *Other licenses*"
        " keep their own license.",
        "",
    ]
    if upstreams:
        lines += ["## Upstream", ""]
        for upstream in upstreams:
            lines.append(f"- **{upstream['name']}**: <{upstream['repo']}> at commit `{upstream['commit']}`,"
                         f" {upstream['license']}")
            authors = info.get("authors", {}).get(upstream["name"], [])
            if authors:
                lines.append(f"  - Authors: {', '.join(authors)}")
        lines += ["", "The original work remains the work of its authors.", "", "## Changes", "",
                  f"Modifications Copyright (C) {years} {PUBLISHER}.", ""]
    else:
        lines += ["## History", "", f"Copyright (C) {years} {PUBLISHER}.", ""]
    lines += [f"- {change['date']}: {change['change']}" for change in sorted(changes, key=lambda c: c["date"])]

    others, credited = [], set()
    for upstream in upstreams:
        for record in upstream["files"]:
            own_license = record.get("license")
            if own_license and own_license != upstream["license"]:
                others.append(_credit(record, own_license))
                credited.add(record["path"])
    for record in info.get("ownFiles", []):
        others.append(_credit({**record, "author": record.get("author", PUBLISHER)}, record["license"]))
        credited.add(record["path"])
    for path, record in sorted((pack_files or {}).items()):
        if path not in credited and record.get("license") and record["license"] != license_id:
            others.append(_credit({**record, "path": path}, record["license"]))
    if others:
        lines += ["", "## Other licenses", ""] + others

    if licenses.requires_source(license_id):
        if not info.get("source"):
            raise ValueError(f"{license_id} requires the source link; none given")
        lines += ["", "## Source", "",
                  f"The corresponding source of this pack: <{info['source']}>. The same archive is served next to"
                  " the pack as `source.zip`."]
    return "\n".join(lines) + "\n"
