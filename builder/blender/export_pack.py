# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Exports a prepared-aircraft scene's pack content (acpack_scene/export.py) from the command line.

    blender --background scene.blend --python export_pack.py -- --out <folder>

The scene must validate without errors. `python -m acpack pack` then turns the folder into the pack.
"""

import sys
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acpack_scene import checks  # noqa: E402
from acpack_scene.export import ExportError, export_content  # noqa: E402


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if "--out" not in argv or not bpy.data.filepath:
        raise SystemExit("export_pack.py: blender --background scene.blend --python export_pack.py -- --out <folder>")
    out = Path(argv[argv.index("--out") + 1]).resolve()
    try:
        data = export_content(bpy.context, out)
    except ExportError as error:
        print(checks.report_text(error.findings), end="")
        print(f"export refused: {error}")
        sys.exit(1)
    flight = data["flight"]
    print(f"exported {data['pack']} to {out}: {len(data['glb'])} GLBs, {len(data['rig'])} joints,"
          f" {len(flight['surfaces'])} surfaces, {len(flight['gear'])} gear legs, {len(flight['sounds'])} sounds,"
          f" liveries {data['liveries']}")
    for warning in data["warnings"]:
        print(f"[warning] {warning}")


main()
