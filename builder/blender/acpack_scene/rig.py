# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Joints (docs/blender-scene.md §3): an empty whose local X is the hinge axis or slide direction, with rig.kind,
rig.channel and rig.map; the moving parts are its children.

The preview poses joints by channel value. It keeps each joint's rest transform in rig.restBasis until the
preview is reset, and Validate refuses a scene with a joint still posed.
"""

import math

import bpy
from mathutils import Matrix

KINDS = ("rotate", "translate", "spin")
LEGS = ("Nose", "MainL", "MainR", "Tail")

# formats.md §3.4: channel -> (low, high), the range the preview sliders and default maps use.
CHANNELS = {
    "surface.aileronL": (-1.0, 1.0), "surface.aileronR": (-1.0, 1.0), "surface.elevator": (-1.0, 1.0),
    "surface.rudder": (-1.0, 1.0), "surface.flaps": (0.0, 1.0), "surface.elevatorTrim": (-1.0, 1.0),
    "engine.propellerRpm": (0.0, 3000.0), "gear.steerDeg": (-30.0, 30.0),
    **{f"gear.compression.{leg}": (0.0, 1.0) for leg in LEGS},
    **{f"gear.wheelSpeed.{leg}": (0.0, 40.0) for leg in LEGS},
    "cockpit.yokePitch": (-1.0, 1.0), "cockpit.yokeRoll": (-1.0, 1.0), "cockpit.pedals": (-1.0, 1.0),
    "cockpit.throttle": (0.0, 1.0), "cockpit.flapLever": (0.0, 1.0), "cockpit.brake.0": (0.0, 1.0),
    "cockpit.brake.1": (0.0, 1.0),
    "telemetry.airspeedKts": (0.0, 200.0), "telemetry.indicatedAirspeedKts": (0.0, 200.0),
    "telemetry.altitudeFt": (0.0, 20000.0), "telemetry.verticalSpeedFpm": (-2000.0, 2000.0),
    "telemetry.pitchDeg": (-90.0, 90.0), "telemetry.rollDeg": (-180.0, 180.0), "telemetry.headingDeg": (0.0, 360.0),
    "telemetry.angleOfAttackDeg": (-20.0, 30.0), "telemetry.engineRpm": (0.0, 3000.0),
}
PREVIEW_FPS = 30.0  # a spin joint previews one frame's turn


def channel_range(channel: str):
    if channel in CHANNELS:
        return CHANNELS[channel]
    if channel.startswith("cosmetic."):
        return (0.0, 1.0)
    return (-1.0, 1.0)


def is_joint(obj) -> bool:
    return obj.type == "EMPTY" and "rig.kind" in obj


def pairs(flat):
    flat = list(flat)
    return [(flat[i], flat[i + 1]) for i in range(0, len(flat) - 1, 2)]


def map_value(flat, x: float) -> float:
    points = pairs(flat)
    if not points:
        return 0.0
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 if x1 == x0 else y0 + (x - x0) / (x1 - x0) * (y1 - y0)
    return points[-1][1]


def default_map(kind: str, channel: str) -> list:
    low, high = channel_range(channel)
    if kind == "spin":
        return [low, low * 6.0, high, high * 6.0]  # rpm to degrees per second
    out = 0.1 if kind == "translate" else 20.0
    if low < 0.0 < high:
        return [low, -out, 0.0, 0.0, high, out]
    return [low, 0.0, high, out]


def motion(kind: str, output: float) -> Matrix:
    if kind == "translate":
        return Matrix.Translation((output, 0.0, 0.0))
    if kind == "spin":
        output /= PREVIEW_FPS
    return Matrix.Rotation(math.radians(output), 4, "X")


def make_joint(context, objects, kind: str, channel: str, name: str, pivot: Matrix):
    """A joint at `pivot` (location and rotation; its X is the axis) between `objects` and their parent."""
    active = context.active_object if context.active_object in objects else objects[0]
    joint = bpy.data.objects.new(name or f"{active.name}.{kind}", None)
    joint.empty_display_type = "ARROWS"
    joint.empty_display_size = 0.15
    for collection in active.users_collection:
        collection.objects.link(joint)
    parent = active.parent
    if parent is not None:
        joint.parent = parent
        joint.matrix_parent_inverse = parent.matrix_world.inverted()
    joint.matrix_world = pivot.normalized()
    context.view_layer.update()
    for obj in objects:
        world = obj.matrix_world.copy()
        obj.parent = joint
        obj.matrix_parent_inverse = joint.matrix_world.inverted()
        obj.matrix_world = world
    joint["rig.kind"] = kind
    joint["rig.channel"] = channel
    joint["rig.map"] = default_map(kind, channel)
    return joint


def _flat(m: Matrix):
    return [v for row in m for v in row]


def _matrix(flat) -> Matrix:
    flat = list(flat)
    return Matrix([flat[0:4], flat[4:8], flat[8:12], flat[12:16]])


def rest_basis(obj) -> Matrix:
    return _matrix(obj["rig.restBasis"]) if "rig.restBasis" in obj else obj.matrix_basis.copy()


def apply_preview(scene, values: dict):
    """Pose every joint whose channel has a value: rest transform, then the joint's motion at that value."""
    for obj in scene.objects:
        if not is_joint(obj) or obj.get("rig.channel") not in values:
            continue
        if "rig.restBasis" not in obj:
            obj["rig.restBasis"] = _flat(obj.matrix_basis)
        output = map_value(obj.get("rig.map", []), values[obj["rig.channel"]])
        obj.matrix_basis = rest_basis(obj) @ motion(obj["rig.kind"], output)


def reset_preview(scene) -> int:
    count = 0
    for obj in scene.objects:
        if "rig.restBasis" in obj:
            obj.matrix_basis = rest_basis(obj)
            del obj["rig.restBasis"]
            count += 1
    return count


def scene_channels(scene) -> list:
    return sorted({obj["rig.channel"] for obj in scene.objects if is_joint(obj) and obj.get("rig.channel")})
