# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Export for iClone (docs/blender-scene.md §7): the aircraft's Exterior and Cockpit as one FBX with a marker at each
seat, grip and foot key point, so a character's pose is made in iClone on the places the app seats it. The file is a
working copy for posing, never part of the pack.
"""

from pathlib import Path

import bpy

from . import physics

MARKED = ("Seat", "Grip", "Foot")
FOLDER = "iclone"


class ICloneError(ValueError):
    pass


def _marker(name, length):
    """A pyramid pointing along local +X, its base at the origin: which way the point faces shows in iClone."""
    w = length * 0.25
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(0, -w, -w), (0, w, -w), (0, w, w), (0, -w, w), (length, 0, 0)], [],
                     [(0, 3, 2, 1), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)])
    return bpy.data.objects.new(name, mesh)


def export_for_iclone(context, blend_dir: Path) -> dict:
    """Writes iclone/<packId>-iclone.fbx beside the .blend: the visible Exterior and Cockpit meshes (textures
    embedded) and a Marker.<Point> pyramid at every Seat, Grip and Foot point (0.25 m for a seat, 0.12 m for a hand
    or foot). Returns {"file", "meshes", "markers"}."""
    scene = context.scene
    meshes = []
    for name in ("Exterior", "Cockpit"):
        collection = bpy.data.collections.get(name)
        if collection is not None:
            meshes += [o for o in collection.all_objects if o.type == "MESH" and o.visible_get()]
    if not meshes:
        raise ICloneError("nothing to export: Exterior and Cockpit have no visible mesh")
    points = [o for o in physics.physics_objects("point", visible=False) if o.get("point.kind") in MARKED]
    out = Path(blend_dir) / FOLDER / f"{scene.get('pack.id') or 'Aircraft'}-iclone.fbx"
    out.parent.mkdir(parents=True, exist_ok=True)

    selected = list(context.selected_objects)
    active = context.view_layer.objects.active
    markers = []
    try:
        for point in points:
            marker = _marker("Marker." + point.name[6:], 0.25 if point.get("point.kind") == "Seat" else 0.12)
            scene.collection.objects.link(marker)
            marker.matrix_world = point.matrix_world.normalized()
            markers.append(marker)
        for obj in selected:
            obj.select_set(False)
        for obj in meshes + markers:
            obj.select_set(True)
        context.view_layer.objects.active = meshes[0]
        bpy.ops.export_scene.fbx(filepath=str(out), use_selection=True, object_types={"MESH"},
                                 use_mesh_modifiers=True, bake_anim=False, path_mode="COPY", embed_textures=True)
        names = [m.name for m in markers]
    finally:
        for marker in markers:
            data = marker.data
            bpy.data.objects.remove(marker)
            bpy.data.meshes.remove(data)
        for obj in context.selected_objects:
            obj.select_set(False)
        for obj in selected:
            if obj.name in context.view_layer.objects:
                obj.select_set(True)
        context.view_layer.objects.active = active
    return {"file": str(out), "meshes": len(meshes), "markers": names}
