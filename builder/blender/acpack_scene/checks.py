# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The prepared scene's checks (docs/blender-scene.md §6). The add-on's Validate, validate.py and the exporter all
run these, so a scene that validates in Blender is one the exporter accepts.

run(scene, blend_dir) returns findings: {"check", "level" ("error" or "warning"), "message", "objects"}.
Errors make the exporter refuse the scene; warnings are for a person to look at.
"""

import json
import math
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

from . import rig
from .layout import exported_collections

UV_GRID = 512  # UV overlap is measured on a grid of this many cells per side
UV_MIN_CELLS = 4  # fewer overlapping cells than this between two meshes are packing noise
MIRROR_TOLERANCE_M = 0.02
SIGNS = {  # channel: (axis of the trailing edge's motion, wanted sign), Blender frame; port is +X, aft +Y
    "surface.aileronL": (2, +1), "surface.aileronR": (2, +1), "surface.elevator": (2, +1),
    "surface.rudder": (0, -1), "surface.flaps": (2, -1),
}


class _Findings(list):
    def add(self, check, level, message, objects=()):
        self.append({"check": check, "level": level, "message": message, "objects": sorted(objects)[:20]})


def _exported_objects(scene):
    seen = set()
    out = []
    for collection in exported_collections(scene):
        for obj in collection.objects:
            if obj.name not in seen:
                seen.add(obj.name)
                out.append(obj)
    return out


def _physics(scene):
    collection = bpy.data.collections.get("Physics")
    return list(collection.all_objects) if collection is not None else []


def _visible_meshes(obj):
    return [m for m in obj.children_recursive if m.type == "MESH" and not m.hide_get() and not m.hide_render]


def check_scene(scene, objects, physics, out: _Findings):
    units = scene.unit_settings
    if units.system != "METRIC" or abs(units.scale_length - 1.0) > 1e-9:
        out.add("units", "error", f"units are {units.system} at scale {units.scale_length}: metric at 1.0 needed")
    for name in ("Exterior", "Physics"):
        if name not in scene.collection.children:
            out.add("collections", "error", f"no {name} collection")
    names = {}
    for obj in scene.objects:
        names.setdefault(obj.name.lower(), []).append(obj.name)
    clashes = [n for group in names.values() if len(group) > 1 for n in group]
    if clashes:
        out.add("names", "error", "names that differ only in case", clashes)
    for obj in objects:
        if obj.type == "MESH":
            m = obj.matrix_world.to_3x3()
            columns = [m.col[i] for i in range(3)]
            if any(abs(c.length - 1.0) > 1e-4 for c in columns) or any(
                    abs(columns[i].dot(columns[j])) > 1e-4 for i, j in ((0, 1), (0, 2), (1, 2))):
                out.add("transforms", "error", f"{obj.name}: scale or shear not applied", [obj.name])
    by_name = {o.name: o for o in physics}
    for name in ("CenterOfMass", "Force.Weight", "EyePoint"):
        if name not in by_name:
            out.add("physics", "error", f"no {name} in Physics")
    gear = {o.name[5:]: o for o in physics if o.name.startswith("Gear.")}
    if not gear:
        out.add("physics", "error", "no Gear.* leg in Physics")
    # Orientation: the nose leg ahead of the mains (or a tail leg behind them), the eye looking forward.
    mains = [o for n, o in gear.items() if n.startswith("Main")]
    if mains:
        y_main = sum(o.matrix_world.translation.y for o in mains) / len(mains)
        if "Nose" in gear and gear["Nose"].matrix_world.translation.y > y_main:
            out.add("orientation", "error", "Gear.Nose is behind the mains: the nose must point towards -Y")
        if "Tail" in gear and gear["Tail"].matrix_world.translation.y < y_main:
            out.add("orientation", "error", "Gear.Tail is ahead of the mains: the nose must point towards -Y")
    eye = by_name.get("EyePoint")
    if eye is not None and eye.matrix_world.to_3x3().col[0].normalized().dot(Vector((0, -1, 0))) < 0.7:
        out.add("orientation", "warning", "EyePoint's local X doesn't look forward (-Y)", ["EyePoint"])


def check_joints(scene, objects, out: _Findings):
    joints = [o for o in objects if rig.is_joint(o)]
    for joint in joints:
        kind, channel, flat = joint.get("rig.kind"), joint.get("rig.channel", ""), list(joint.get("rig.map", []))
        problems = []
        if kind not in rig.KINDS:
            problems.append(f"rig.kind {kind!r} unknown")
        if not channel:
            problems.append("no rig.channel")
        points = rig.pairs(flat)
        if len(flat) % 2 or len(points) < 2:
            problems.append("rig.map needs at least two input, output pairs")
        elif any(b[0] <= a[0] for a, b in zip(points, points[1:])):
            problems.append("rig.map inputs must increase")
        if "rig.restBasis" in joint:
            problems.append("still posed by the preview: Reset preview")
        if not _visible_meshes(joint):
            out.add("joints", "warning", f"{joint.name}: moves no visible mesh", [joint.name])
        for problem in problems:
            out.add("joints", "error", f"{joint.name}: {problem}", [joint.name])
    return joints


def check_signs(joints, out: _Findings):
    """formats.md §3.3 on the scene's own joints, at the rest pose."""
    for joint in joints:
        channel = joint.get("rig.channel", "")
        if "rig.restBasis" in joint:
            continue
        world = joint.matrix_world
        axis = world.to_3x3().col[0].normalized()
        pivot = world.translation
        if channel == "engine.propellerRpm" and joint.get("rig.kind") == "spin":
            output = rig.map_value(joint["rig.map"], rig.channel_range(channel)[1])
            # Clockwise from the cockpit (looking towards -Y) is a right-handed turn about -Y.
            if output * axis.dot(Vector((0, -1, 0))) < 0:
                out.add("signs", "warning", f"{joint.name}: the propeller turns counter-clockwise seen from the"
                        " cockpit; right only for a left-hand propeller", [joint.name])
            continue
        if channel not in SIGNS or joint.get("rig.kind") != "rotate":
            continue
        points = [m.matrix_world @ v.co for m in _visible_meshes(joint) for v in m.data.vertices]
        if not points:
            continue
        trailing = max(points, key=lambda p: p.y)  # aft is +Y
        angle = math.radians(rig.map_value(joint["rig.map"], 1.0))
        moved = pivot + Matrix.Rotation(angle, 3, axis) @ (trailing - pivot)
        component, wanted = SIGNS[channel]
        delta = moved[component] - trailing[component]
        if abs(delta) > 1e-6 and (delta > 0) != (wanted > 0):
            what = {"surface.rudder": "to port", "surface.flaps": "up"}.get(channel, "down")
            out.add("signs", "error", f"{joint.name}: +1 on {channel} moves the trailing edge {what}"
                    " (formats.md §3.3): Flip sign", [joint.name])


def check_physics(physics, joints, out: _Findings):
    by_name = {o.name: o for o in physics}
    channels = {j.get("rig.channel") for j in joints}
    for obj in physics:
        if obj.name.startswith("Panel."):
            modulator = obj.get("fm.modulator", "")
            if modulator and not modulator.startswith("surface."):
                out.add("modulators", "error", f"{obj.name}: fm.modulator {modulator!r} is not a surface channel",
                        [obj.name])
            elif modulator and modulator not in channels:
                out.add("modulators", "error", f"{obj.name}: no joint moves on {modulator}", [obj.name])
        if obj.name.startswith("Gear."):
            sag, travel = obj.get("fm.staticSagM"), obj.get("fm.travelM")
            if sag is None or travel is None or not 0.0 < sag < travel:
                out.add("gear", "error", f"{obj.name}: needs 0 < fm.staticSagM ({sag}) < fm.travelM ({travel})",
                        [obj.name])
    weight, centre = by_name.get("Force.Weight"), by_name.get("CenterOfMass")
    if weight is not None and centre is not None and \
            (weight.matrix_world.translation - centre.matrix_world.translation).length > 0.01:
        out.add("weight", "error", "Force.Weight is not on CenterOfMass", ["Force.Weight"])
    # Symmetric pairs: <stem>L at +X mirrored by <stem>R at -X.
    candidates = {o.name: o for o in physics if o.name.split(".", 1)[0] in ("Panel", "Gear", "Light", "Strike")}
    for name, left in candidates.items():
        if not name.endswith("L") or name[:-1] + "R" not in candidates:
            continue
        right = candidates[name[:-1] + "R"]
        a, b = left.matrix_world.translation, right.matrix_world.translation
        if a.x <= 0:
            out.add("symmetry", "error", f"{name} is not on the port side (+X)", [name])
        elif abs(a.x + b.x) > MIRROR_TOLERANCE_M or abs(a.y - b.y) > MIRROR_TOLERANCE_M or \
                abs(a.z - b.z) > MIRROR_TOLERANCE_M:
            out.add("symmetry", "error", f"{name} and {right.name} don't mirror across the YZ plane", [name, right.name])


def _material_images(material):
    if material is None or not material.use_nodes:
        return []
    return [n.image for n in material.node_tree.nodes if n.type == "TEX_IMAGE" and n.image is not None]


def check_uvs(objects, out: _Findings):
    """No overlap on the first UV map within one texture set (material with an image), except between meshes
    that name each other in uv.shareWith; no UVs outside 0..1."""
    import numpy as np

    triangles = {}  # material name -> [(owner, (3, 2) array)]
    outside = set()
    for obj in objects:
        if obj.type != "MESH" or not obj.data.uv_layers:
            continue
        mesh = obj.data
        uv = mesh.uv_layers[0].data
        textured = {i for i, slot in enumerate(obj.material_slots) if _material_images(slot.material)}
        if not textured:
            continue
        mesh.calc_loop_triangles()
        for tri in mesh.loop_triangles:
            if tri.material_index not in textured:
                continue
            points = np.array([uv[i].uv for i in tri.loops], dtype=np.float64)
            if points.min() < -1e-4 or points.max() > 1.0001:
                outside.add(obj.name)
                continue
            name = obj.material_slots[tri.material_index].material.name
            triangles.setdefault(name, []).append((obj.name, points))
    for name in sorted(outside):
        out.add("uvs", "error", f"{name}: UVs outside 0..1 (tiled or offset): unwrap for Painter", [name])

    share = {}
    for obj in objects:
        for other in (obj.get("uv.shareWith") or "").replace(",", " ").split():
            share.setdefault(obj.name, set()).add(other)
            share.setdefault(other, set()).add(obj.name)
    n = UV_GRID
    centres = (np.arange(n) + 0.5) / n
    for material, tris in sorted(triangles.items()):
        owner_index = {o: i for i, o in enumerate(sorted({o for o, _p in tris}))}
        owners = list(owner_index)
        grid = np.full((n, n), -1, dtype=np.int32)
        overlaps = {}
        for owner, p in tris:
            (x0, y0), (x1, y1), (x2, y2) = p
            area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
            if abs(area) < 1e-12:
                continue
            i0, i1 = int(max(min(x0, x1, x2) * n - 0.5, 0)), int(min(max(x0, x1, x2) * n + 0.5, n - 1))
            j0, j1 = int(max(min(y0, y1, y2) * n - 0.5, 0)), int(min(max(y0, y1, y2) * n + 0.5, n - 1))
            xs, ys = np.meshgrid(centres[i0:i1 + 1], centres[j0:j1 + 1], indexing="ij")
            sign = 1.0 if area > 0 else -1.0
            w0 = ((x1 - xs) * (y2 - ys) - (x2 - xs) * (y1 - ys)) * sign
            w1 = ((x2 - xs) * (y0 - ys) - (x0 - xs) * (y2 - ys)) * sign
            w2 = ((x0 - xs) * (y1 - ys) - (x1 - xs) * (y0 - ys)) * sign
            inside = (w0 > 1e-12) & (w1 > 1e-12) & (w2 > 1e-12)
            if not inside.any():
                continue
            cells = grid[i0:i1 + 1, j0:j1 + 1]
            me = owner_index[owner]
            taken = cells[inside]
            for other in np.unique(taken[taken >= 0]):
                key = tuple(sorted((owners[other], owner)))
                overlaps[key] = overlaps.get(key, 0) + int((taken == other).sum())
            cells[inside & (cells < 0)] = me
        for (a, b), count in sorted(overlaps.items()):
            if count < UV_MIN_CELLS or b in share.get(a, ()):
                continue
            where = a if a == b else f"{a} and {b}"
            out.add("uvs", "error", f"{material}: {where} overlap on {count} of {n * n} UV cells", {a, b})


def check_images(objects, blend_dir: Path, out: _Findings):
    """Every image a material uses is a file in textures/<livery>/, all in one livery (the default), and every
    other livery folder has the same file names."""
    images = {}
    for obj in objects:
        for slot in getattr(obj, "material_slots", []):
            for image in _material_images(slot.material):
                images[image.name] = image
    textures = blend_dir / "textures"
    liveries, used = set(), set()
    for image in images.values():
        if image.packed_file is not None:
            out.add("images", "error", f"image {image.name} is packed in the .blend: keep it as a file")
            continue
        path = Path(bpy.path.abspath(image.filepath, start=str(blend_dir))).resolve()
        try:
            relative = path.relative_to(textures.resolve())
        except ValueError:
            out.add("images", "error", f"image {image.name} is not in textures/<livery>/: {image.filepath}")
            continue
        if len(relative.parts) != 2:
            out.add("images", "error", f"image {image.name} is not directly in a livery folder: {relative.as_posix()}")
            continue
        if not path.is_file():
            out.add("images", "error", f"image {image.name}: {relative.as_posix()} doesn't exist")
        liveries.add(relative.parts[0])
        used.add(relative.parts[1])
    if len(liveries) > 1:
        out.add("images", "error", f"images come from several livery folders: {sorted(liveries)}")
    if len(liveries) == 1 and textures.is_dir():
        default = next(iter(liveries))
        for folder in sorted(p for p in textures.iterdir() if p.is_dir() and p.name != default):
            missing = sorted(name for name in used if not (folder / name).is_file())
            if missing:
                out.add("liveries", "error", f"livery {folder.name} lacks {len(missing)} of the default's files: "
                        f"{', '.join(missing[:5])}")


def check_sounds(physics, blend_dir: Path, out: _Findings):
    for obj in physics:
        if not obj.name.startswith("Sound."):
            continue
        source = obj.get("snd.source", "")
        if not source:
            out.add("sounds", "error", f"{obj.name}: no snd.source", [obj.name])
            continue
        if source.startswith("app:"):
            continue
        path = blend_dir / "sounds" / source
        sidecar = path.with_name(path.name + ".license.json")
        if not path.is_file():
            out.add("sounds", "error", f"{obj.name}: sounds/{source} doesn't exist", [obj.name])
        elif not sidecar.is_file():
            out.add("sounds", "error", f"{obj.name}: sounds/{source} has no license sidecar", [obj.name])
        else:
            try:
                if not json.loads(sidecar.read_text(encoding="utf-8")).get("license"):
                    raise ValueError
            except ValueError:
                out.add("sounds", "error", f"{obj.name}: {sidecar.name} has no license", [obj.name])


def run(scene, blend_dir) -> list:
    blend_dir = Path(blend_dir) if blend_dir else Path(".")
    out = _Findings()
    objects = _exported_objects(scene)
    physics = _physics(scene)
    check_scene(scene, objects, physics, out)
    joints = check_joints(scene, objects, out)
    check_signs(joints, out)
    check_physics(physics, joints, out)
    check_uvs(objects, out)
    check_images(objects, blend_dir, out)
    check_sounds(physics, blend_dir, out)
    return list(out)


def summary(findings) -> str:
    errors = sum(1 for f in findings if f["level"] == "error")
    warnings = len(findings) - errors
    return "passed" if not findings else f"{errors} errors, {warnings} warnings"


def report_text(findings) -> str:
    lines = [f"Validation: {summary(findings)}", ""]
    for finding in findings:
        lines.append(f"[{finding['level']}] {finding['check']}: {finding['message']}")
    return "\n".join(lines) + "\n"
