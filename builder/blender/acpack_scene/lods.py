# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Make LODs (blender-scene.md §2.1): Exterior copied into Exterior.LOD1, Exterior.LOD2... with fewer triangles.

Each level is a copy of the whole Exterior: every object named as in Exterior with .LOD<n> added, joints with their
rig properties, parents, hidden parts and part groups (Group.<name>.LOD<n>) as in Exterior, so the rig drives every
level alike. Meshes keep their materials and UVs (the livery's textures fit every level) and are decimated, each to
the level's ratio of its triangles but never below MIN_TRIANGLES. The levels are made again from Exterior each time,
so LODs follow the last change to Exterior, after the unwrap and the joints.
"""

import re

import bpy

from . import rig

RATIOS_PROP = "pack.lodRatios"  # scene property: each level's share of Exterior's triangles, "0.5 0.25"
DEFAULT_RATIOS = (0.5, 0.25)
MIN_TRIANGLES = 24  # a mesh is never decimated below this many triangles (or its own count when fewer)
PREFIX = "Exterior.LOD"
SUFFIX = re.compile(r"\.LOD(\d+)$")


class LodError(ValueError):
    pass


def ratios(scene) -> list:
    """The scene's LOD ratios (pack.lodRatios, numbers separated by spaces or commas), else DEFAULT_RATIOS."""
    text = str(scene.get(RATIOS_PROP) or "").replace(",", " ").split()
    try:
        values = [float(v) for v in text] or list(DEFAULT_RATIOS)
    except ValueError:
        raise LodError(f"{RATIOS_PROP} must be numbers, such as 0.5 0.25: {scene.get(RATIOS_PROP)!r}")
    if any(not 0.0 < v < 1.0 for v in values) or any(b >= a for a, b in zip(values, values[1:])):
        raise LodError(f"{RATIOS_PROP}: each level a ratio between 0 and 1, each below the one before: {values}")
    return values


def level_collections(scene) -> list:
    """The scene's Exterior.LOD<n> collections, by level."""
    found = [c for c in scene.collection.children if c.name.startswith(PREFIX) and c.name[len(PREFIX):].isdigit()]
    return sorted(found, key=lambda c: int(c.name[len(PREFIX):]))


def base_name(name: str) -> str:
    """A LOD copy's name without its .LOD<n>."""
    return SUFFIX.sub("", name)


def triangles(obj) -> int:
    if obj.type != "MESH":
        return 0
    return sum(len(p.vertices) - 2 for p in obj.data.polygons)


def _remove_level(collection):
    meshes = set()
    for obj in list(collection.all_objects):
        if obj.type == "MESH":
            meshes.add(obj.data)
        bpy.data.objects.remove(obj)
    for child in list(collection.children_recursive):
        bpy.data.collections.remove(child)
    bpy.data.collections.remove(collection)
    for mesh in meshes:
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)


def _copy_level(context, exterior, level: int, ratio: float) -> dict:
    suffix = f".LOD{level}"
    root = bpy.data.collections.new(f"{PREFIX}{level}")
    context.scene.collection.children.link(root)
    collections = {exterior: root}

    def mirror(parent):
        for child in parent.children:
            copy = bpy.data.collections.new(child.name + suffix)
            collections[parent].children.link(copy)
            collections[child] = copy
            mirror(child)
    mirror(exterior)
    copies = {}
    for obj in exterior.all_objects:
        copy = obj.copy()
        if obj.type == "MESH":
            copy.data = obj.data.copy()
        copy.name = obj.name + suffix
        for owner in obj.users_collection:
            if owner in collections:
                collections[owner].objects.link(copy)
        copies[obj] = copy
    for obj, copy in copies.items():
        copy.parent = copies.get(obj.parent, obj.parent)
        copy.matrix_parent_inverse = obj.matrix_parent_inverse.copy()
    context.view_layer.update()
    for obj, copy in copies.items():
        copy.hide_set(obj.hide_get())

    before = after = 0
    for obj, copy in copies.items():
        count = triangles(obj)
        if not count:
            continue
        before += count
        target = max(round(count * ratio), min(count, MIN_TRIANGLES))
        if target < count:
            modifier = copy.modifiers.new("LOD", "DECIMATE")
            modifier.decimate_type = "COLLAPSE"
            modifier.ratio = target / count
            modifier.use_collapse_triangulate = True
            context.view_layer.update()
            evaluated = copy.evaluated_get(context.evaluated_depsgraph_get())
            mesh = bpy.data.meshes.new_from_object(evaluated, preserve_all_data_layers=True,
                                                   depsgraph=context.evaluated_depsgraph_get())
            copy.modifiers.remove(modifier)
            old = copy.data
            copy.data = mesh
            mesh.name = old.name
            bpy.data.meshes.remove(old)
        after += triangles(copy)
    return {"collection": root.name, "ratio": ratio, "objects": len(copies), "trianglesBefore": before,
            "triangles": after}


def make_lods(context, level_ratios=None) -> list:
    """Exterior.LOD1... made again from Exterior, one per ratio (by default the scene's pack.lodRatios). Every
    earlier Exterior.LOD<n> collection is replaced. Returns per level its objects and triangles."""
    scene = context.scene
    exterior = scene.collection.children.get("Exterior")
    if exterior is None or not exterior.all_objects:
        raise LodError("no Exterior collection with objects to make LODs of")
    values = list(level_ratios) if level_ratios else ratios(scene)
    for collection in level_collections(scene):
        _remove_level(collection)
    out = [_copy_level(context, exterior, level, ratio) for level, ratio in enumerate(values, 1)]
    for collection in level_collections(scene):
        layer = _layer(context.view_layer.layer_collection, collection.name)
        if layer is not None:  # shown only when asked for, so Exterior isn't drawn twice
            layer.hide_viewport = True
    return out


def _layer(layer, name):
    if layer.collection.name == name:
        return layer
    for child in layer.children:
        found = _layer(child, name)
        if found is not None:
            return found
    return None


def check(scene) -> list:
    """(level, message, objects) for every LOD level that wouldn't follow Exterior: objects that aren't copies of an
    Exterior object, joints missing or differing (kind, channel, map, pivot), levels with no fewer triangles than
    the level before."""
    exterior = scene.collection.children.get("Exterior")
    if exterior is None:
        return []
    originals = {obj.name: obj for obj in exterior.all_objects}
    problems = []
    previous = sum(triangles(o) for o in originals.values())
    for collection in level_collections(scene):
        suffix = f".LOD{collection.name[len(PREFIX):]}"
        members = {obj.name: obj for obj in collection.all_objects}
        strays = [n for n in members if not n.endswith(suffix) or n[:-len(suffix)] not in originals]
        if strays:
            problems.append(("error", f"{collection.name}: not named as an Exterior object with {suffix}", strays))
        for name, joint in originals.items():
            if not rig.is_joint(joint):
                continue
            copy = members.get(name + suffix)
            if copy is None:
                problems.append(("error", f"{collection.name}: no copy of the joint {name}", [name]))
                continue
            same = all(copy.get(k) == joint.get(k) for k in ("rig.kind", "rig.channel")) and \
                list(copy.get("rig.map", [])) == list(joint.get("rig.map", []))
            moved = (copy.matrix_world.translation - joint.matrix_world.translation).length > 1e-4 or \
                (copy.matrix_world.to_3x3().col[0] - joint.matrix_world.to_3x3().col[0]).length > 1e-4
            if not same or moved:
                problems.append(("error", f"{collection.name}: {copy.name} differs from {name} (kind, channel,"
                                          " map or pivot): Make LODs again", [copy.name]))
        count = sum(triangles(o) for o in members.values())
        if count >= previous:
            problems.append(("warning", f"{collection.name}: {count} triangles, no fewer than the level before",
                             [collection.name]))
        previous = count
    return problems


def level_objects(scene) -> set:
    """The names of every object in an Exterior.LOD<n> collection."""
    return {obj.name for collection in level_collections(scene) for obj in collection.all_objects}
