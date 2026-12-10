# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Validates a prepared-aircraft scene from the command line, with the add-on's checks (blender-scene.md §6).

    blender --background scene.blend --python validate.py [-- --json findings.json]

Prints the findings and exits with 1 if any is an error.
"""

import json
import sys
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acpack_scene import checks  # noqa: E402


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if not bpy.data.filepath:
        raise SystemExit("validate.py: open a saved .blend (blender --background scene.blend --python validate.py)")
    findings = checks.run(bpy.context.scene, Path(bpy.data.filepath).parent)
    print(checks.report_text(findings), end="")
    if "--json" in argv:
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps(findings, indent=2) + "\n", encoding="utf-8")
    sys.exit(1 if any(f["level"] == "error" for f in findings) else 0)


main()
