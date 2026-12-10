# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Normalize an imported model to the scene frame (docs/blender-scene.md §1): the nose towards -Y, up +Z, metres,
the reference point at the world origin, transforms applied on meshes.

Every mesh's world transform is baked into its vertices and the object is left at identity, as the FlightGear
importer leaves its meshes. Empties and other objects keep location and rotation, without scale. Shared mesh data is
made single-user first. A mirroring transform flips the faces back outwards.
"""

import bmesh
import bpy
from mathutils import Matrix, Vector

AXES = {"+X": (1, 0, 0), "-X": (-1, 0, 0), "+Y": (0, 1, 0), "-Y": (0, -1, 0), "+Z": (0, 0, 1), "-Z": (0, 0, -1)}


class NormalizeError(ValueError):
    pass


def axes_rotation(nose: str, up: str) -> Matrix:
    """The rotation taking the model's nose and up axes to the scene's -Y and +Z."""
    n, u = Vector(AXES[nose]), Vector(AXES[up])
    if abs(n.dot(u)) > 1e-6:
        raise NormalizeError(f"nose {nose} and up {up} are not perpendicular")
    source = Matrix((n, u, n.cross(u))).transposed()
    target_n, target_u = Vector((0, -1, 0)), Vector((0, 0, 1))
    target = Matrix((target_n, target_u, target_n.cross(target_u))).transposed()
    return (target @ source.transposed()).to_4x4()


def _with_descendants(objects):
    out = []
    for obj in objects:
        for item in [obj, *obj.children_recursive]:
            if item not in out:
                out.append(item)
    return out


def _depth(obj):
    n = 0
    while obj.parent is not None:
        obj, n = obj.parent, n + 1
    return n


def normalize(context, objects, nose="-Y", up="+Z", scale=1.0, length_m=0.0, origin=None) -> dict:
    """`origin`: the point (world, before normalizing) that becomes the reference point; None keeps the origin.
    `length_m` > 0 scales the model so its extent along the nose axis is that length, instead of `scale`."""
    objects = _with_descendants(objects)
    for obj in objects:
        if obj.type == "MESH" and any(m.type == "ARMATURE" for m in obj.modifiers):
            raise NormalizeError(f"{obj.name} is skinned to an armature: split it into parts first")
        if obj.type == "ARMATURE":
            raise NormalizeError(f"{obj.name} is an armature: our rig is joint empties, not bones")
    rotation = axes_rotation(nose, up)
    shift = Matrix.Translation(-Vector(origin)) if origin is not None else Matrix.Identity(4)
    worlds = {obj: obj.matrix_world.copy() for obj in objects}
    if length_m > 0.0:
        ys = [(rotation @ shift @ worlds[o] @ v.co).y for o in objects if o.type == "MESH" for v in o.data.vertices]
        if not ys or max(ys) - min(ys) < 1e-9:
            raise NormalizeError("no mesh to measure the length on")
        scale = length_m / (max(ys) - min(ys))
    transform = Matrix.Scale(scale, 4) @ rotation @ shift

    meshes = 0
    for obj in sorted(objects, key=_depth):
        world = transform @ worlds[obj]
        if obj.type == "MESH":
            if obj.data.users > 1:
                obj.data = obj.data.copy()
            obj.data.transform(world, shape_keys=True)
            if world.determinant() < 0:
                mesh = bmesh.new()
                mesh.from_mesh(obj.data)
                bmesh.ops.reverse_faces(mesh, faces=mesh.faces)
                mesh.to_mesh(obj.data)
                mesh.free()
            obj.data.update()
            obj.matrix_world = Matrix.Identity(4)
            meshes += 1
        else:
            location, quaternion, _scale = world.decompose()
            obj.matrix_world = Matrix.LocRotScale(location, quaternion, None)
        context.view_layer.update()
    return {"objects": len(objects), "meshes": meshes, "scale": scale}
