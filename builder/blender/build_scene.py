# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Builds a prepared-aircraft scene (docs/blender-scene.md) from a scene plan (acpack/flightgear/plan.py).

    blender --background --factory-startup --python build_scene.py -- scene-plan.json out.blend

Reads only the plan and the images it names; image paths are stored relative to the .blend. The objects are made
by the add-on's own code (acpack_scene/layout.py), so imported and hand-prepared scenes are built alike.
"""

import json
import sys
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acpack_scene.flightdata import AXES_TEXT, default_axes  # noqa: E402
from acpack_scene.layout import build_objects, ensure_collections, make_material  # noqa: E402


def main():
    argv = sys.argv[sys.argv.index("--") + 1:]
    plan_path, blend_path = Path(argv[0]).resolve(), Path(argv[1]).resolve()
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if plan.get("formatVersion") != 1:
        raise SystemExit(f"scene plan format {plan.get('formatVersion')} unknown")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    collections = ensure_collections(bpy.context.scene)
    materials = [make_material(record, plan_path.parent) for record in plan["materials"]]
    objects = build_objects(plan["objects"], collections, materials)

    bpy.context.view_layer.layer_collection.children["Reference"].hide_viewport = True
    scene = bpy.context.scene
    scene["pack.id"] = plan["pack"]
    scene["pack.license"] = plan["license"]
    texts = dict(plan["texts"])
    texts.setdefault(AXES_TEXT, json.dumps(default_axes(json.loads(texts.get("fm.params.json", "{}"))), indent=2)
                     + "\n")
    for name, text in texts.items():
        block = bpy.data.texts.new(name)
        block.write(text)
        if name.startswith("fm."):  # the upstream's figures; painter.sets.json is our own configuration
            block["src.license"] = plan["textLicense"]
    bpy.data.texts.new("upstream.txt").write(f"{plan['upstream']['repo']} at {plan['upstream']['commit']}\n")

    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path), relative_remap=True, compress=True)
    bpy.ops.file.make_paths_relative()
    bpy.ops.wm.save_mainfile(compress=True)
    print(f"built {blend_path.name}: {len(objects)} objects, {len(materials)} materials")


main()
