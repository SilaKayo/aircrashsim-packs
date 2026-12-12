# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Export a prepared scene's pack content (formats.md): what the pack holds, ready for the builder's `acpack pack`,
which writes the binary files, the ZIPs and the manifest.

    <out>/
      pack-data.json            the rig and flight records in the pack frame, the files' licenses
      common/                   exterior_lod0.glb..., cockpit.glb, sounds/
      sd/textures/<livery>/     the liveries (PNG) at most `pack.sdMaxPx` (1024) on a side, or a texture set's own
                                painter.sdSize; every pack has it
      hd/textures/<livery>/     the liveries at full size; left out when `pack.hd` is off, or when no texture is
                                larger than its sd size (hd would repeat sd)

The scene must validate (checks.py) without errors. GLBs are Blender's glTF export of each exported collection, with
custom properties as extras and each image referenced by its file name, resolved against the livery's folder.
`acpack pack` encodes the PNGs to KTX2 (pack-data.json's textureModes: the images of a set given painter.basis).
"""

import contextlib
import json
import shutil
import tempfile
import urllib.parse
from pathlib import Path

import bpy
from mathutils import Matrix, Quaternion, Vector

from . import checks, flightdata, lods, rig
from .layout import exported_collections
from .physics import plate_hides

FORMAT_VERSION = 1
SD_MAX_PX = 1024
HD_PROP = "pack.hd"  # scene property: off for a pack with the sd flavor only
# The flight model's own defaults (the app's gear leg), written where a Gear.* object doesn't set the field.
GEAR_DEFAULTS = {"reboundDampingScale": 1.0, "bumpStopEngageFraction": 0.75, "bumpStopStiffnessRatio": 4.0,
                 "frictionMu": 0.7, "rollingResistance": 0.02, "corneringStiffnessPerLoad": 8.0,
                 "maxBrakeForceN": 4000.0, "dampingRatio": 0.5, "steer": 0, "maxSteerDeg": 0.0, "brakeChannel": -1}
LIGHT_DEFAULTS = {"strength": 1.0, "blink": "", "cycleSeconds": 0.0, "glowScale": 1.0, "glowSizeM": 0.15,
                  "maxIntensity": 1.0, "innerConeDeg": 20.0, "outerConeDeg": 35.0, "attenuationM": 30.0}


class ExportError(ValueError):
    def __init__(self, message, findings=()):
        super().__init__(message)
        self.findings = list(findings)


# The pack frame: x forward, y right, z up (formats.md §1) ------------------------------------------------------------

def _r(values, digits=6):
    return [round(float(v), digits) for v in values]


def point(v) -> list:
    return _r((-v[1], -v[0], v[2]))


def direction(v) -> list:
    d = Vector((-v[1], -v[0], v[2]))
    return _r(d.normalized() if d.length > 1e-12 else d)


def rotation(matrix) -> Quaternion:
    """The rotation turning the pack frame's axes onto the object's: its X and Z mapped to the pack frame,
    Y completing them (Z × X)."""
    m = matrix.to_3x3()
    x = Vector(direction(m.col[0]))
    z = Vector(direction(m.col[2]))
    z = (z - x * z.dot(x)).normalized()
    y = z.cross(x)
    return Matrix((x, y, z)).transposed().to_quaternion()


def quat(q: Quaternion) -> list:
    return _r((q.x, q.y, q.z, q.w))


def _origin(obj):
    return obj.matrix_world.translation


# Collections and objects -----------------------------------------------------------------------------------------------

def glb_collections(scene):
    """(file stem, collection, mesh kind) of every exported top collection."""
    out = []
    for collection in scene.collection.children:
        if collection.name == "Exterior":
            out.append(("exterior_lod0", collection, "exterior"))
        elif collection.name.startswith("Exterior.LOD") and collection.name[12:].isdigit():
            out.append((f"exterior_lod{int(collection.name[12:])}", collection, "exterior"))
        elif collection.name == "Cockpit":
            out.append(("cockpit", collection, "cockpit"))
    return out


def _lod_suffix(collection):
    return f".LOD{int(collection.name[12:])}" if collection.name.startswith("Exterior.LOD") else ""


def part_groups(scene):
    groups = set()
    for _stem, collection, _kind in glb_collections(scene):
        groups.update(lods.base_name(c.name)[6:] for c in collection.children_recursive if c.name.startswith("Group."))
    return sorted(groups)


# GLB -----------------------------------------------------------------------------------------------------------------

def _layer_collections(layer, names, ancestors=()):
    """The layer collections of the named collections and of the collections holding them."""
    for child in layer.children:
        if child.collection.name in names:
            yield from ancestors
            yield child
        yield from _layer_collections(child, names, ancestors + (child,))


def _glb_from_gltf(gltf_path: Path, glb_path: Path, strip_suffix: str) -> list:
    """Pack Blender's .gltf and .bin into one GLB; images keep only their file name. Returns the node names."""
    data = json.loads(gltf_path.read_text(encoding="utf-8"))
    for image in data.get("images", []):
        if "uri" in image:
            name = Path(urllib.parse.unquote(image["uri"])).name
            image["uri"] = urllib.parse.quote(name)
    if strip_suffix:
        for node in data.get("nodes", []):
            if node.get("name", "").endswith(strip_suffix):
                node["name"] = node["name"][:-len(strip_suffix)]
    binary = b""
    buffers = data.get("buffers", [])
    if len(buffers) > 1:
        raise ExportError(f"{gltf_path.name}: {len(buffers)} buffers, one expected")
    if buffers:
        binary = (gltf_path.parent / urllib.parse.unquote(buffers[0].pop("uri"))).read_bytes()
        buffers[0]["byteLength"] = len(binary)
    text = json.dumps(data, separators=(",", ":")).encode("utf-8")
    text += b" " * (-len(text) % 4)
    binary += b"\0" * (-len(binary) % 4)
    chunks = len(text).to_bytes(4, "little") + b"JSON" + text
    if binary:
        chunks += len(binary).to_bytes(4, "little") + b"BIN\0" + binary
    glb_path.write_bytes(b"glTF" + (2).to_bytes(4, "little") + (12 + len(chunks)).to_bytes(4, "little") + chunks)
    return [node.get("name", "") for node in data.get("nodes", [])]


@contextlib.contextmanager
def exposed(context, collections, objects):
    """The collections included and shown and the objects shown and selected (the active one the first), for an
    exporter that takes the selection; everything put back afterwards."""
    names = {c.name for c in collections} | {c.name for col in collections for c in col.children_recursive}
    layers = list(dict.fromkeys(_layer_collections(context.view_layer.layer_collection, names)))
    saved_layers = [(layer, layer.exclude, layer.hide_viewport) for layer in layers]
    saved = [(obj, obj.hide_get(), obj.hide_viewport, obj.hide_select, obj.select_get())
             for obj in context.view_layer.objects]
    active = context.view_layer.objects.active
    try:
        for layer in layers:
            layer.exclude = False
            layer.hide_viewport = False
        for obj in context.view_layer.objects:
            obj.select_set(False)
        for obj in objects:
            obj.hide_set(False)
            obj.hide_viewport = False
            obj.hide_select = False
            obj.select_set(True)
        if objects:
            context.view_layer.objects.active = objects[0]
        yield
    finally:
        for obj, hidden, hide_viewport, hide_select, selected in saved:
            obj.hide_viewport = hide_viewport
            obj.hide_select = hide_select
            obj.hide_set(hidden)
            obj.select_set(selected and not hidden)
        for layer, exclude, hide_viewport in saved_layers:
            layer.exclude = exclude
            layer.hide_viewport = hide_viewport
        context.view_layer.objects.active = active


def export_glb(context, collection, glb_path: Path, work: Path) -> list:
    """Blender's glTF export of a collection and its part groups, hidden parts included."""
    gltf_path = work / f"{glb_path.stem}.gltf"
    with exposed(context, [collection], list(collection.all_objects)):
        bpy.ops.export_scene.gltf(
            filepath=str(gltf_path), check_existing=False, export_format="GLTF_SEPARATE", use_selection=True,
            use_visible=False, export_extras=True, export_keep_originals=True, export_animations=False,
            export_yup=True, export_apply=False, export_cameras=False, export_lights=False, export_skins=False,
            export_morph=False, export_materials="EXPORT", export_texcoords=True, export_normals=True)
    return _glb_from_gltf(gltf_path, glb_path, _lod_suffix(collection))


# Records ---------------------------------------------------------------------------------------------------------------

def joint_records(scene) -> list:
    """formats.md §3.2. Blender's right-handed angles become the pack frame's (left-handed) by a sign flip."""
    out, seen = [], set()
    for _stem, collection, kind in glb_collections(scene):
        suffix = _lod_suffix(collection)
        for obj in collection.all_objects:
            if not rig.is_joint(obj):
                continue
            name = obj.name[:-len(suffix)] if suffix and obj.name.endswith(suffix) else obj.name
            if name in seen:
                continue
            seen.add(name)
            motion = obj["rig.kind"]
            flip = -1.0 if motion in ("rotate", "spin") else 1.0
            world = obj.matrix_world
            out.append({"node": name, "mesh": kind, "kind": rig.KINDS.index(motion), "channel": obj["rig.channel"],
                        "origin": point(world.translation), "axis": direction(world.to_3x3().col[0]),
                        "map": [[round(x, 6), round(y * flip, 6)] for x, y in rig.pairs(obj["rig.map"])]})
    return out


def _props(obj, prefix="fm."):
    return {key[len(prefix):]: obj[key] for key in obj.keys() if key.startswith(prefix)}


def _number(value, default=0.0):
    return float(value) if isinstance(value, (int, float)) else default


def surface_records(physics) -> list:
    out = []
    for surface in sorted((o for o in physics if o.name.startswith("Surface.")), key=lambda o: o.name):
        props = _props(surface)
        q_surface = rotation(surface.matrix_world)
        origin = surface.matrix_world.translation
        panels = []
        for panel in sorted((c for c in surface.children if c.name.startswith("Panel.")), key=lambda o: o.name):
            p = _props(panel)
            relative = q_surface.inverted() @ (Vector(point(panel.matrix_world.translation)) - Vector(point(origin)))
            dims = panel.dimensions
            panels.append({"name": panel.name[6:], "origin": _r(relative),
                           "rotation": quat(q_surface.inverted() @ rotation(panel.matrix_world)),
                           "chordM": round(dims.x, 6), "spanM": round(dims.y, 6),
                           "chordFraction": _number(p.get("chordFraction"), 0.25), "modulator": p.get("modulator", ""),
                           "controlAlphaEffectiveness": _number(p.get("controlAlphaEffectiveness"), 0.5),
                           "fullScaleN": _number(p.get("fullScaleN"), 1000.0)})
        polar = flightdata.surface_polar(surface)
        out.append({"name": surface.name[8:], "origin": point(origin), "rotation": quat(q_surface),
                    "incidenceDeg": _number(props.get("incidenceDeg")),
                    "dynamicPressureRatio": _number(props.get("dynamicPressureRatio"), 1.0),
                    "downwashRetained": _number(props.get("downwashRetained"), 1.0),
                    "sweepDeg": _number(props.get("sweepDeg")),
                    "aspectRatioOverride": _number(props.get("aspectRatioOverride")),
                    "polar": polar, "panels": panels})
    return out


def point_node(scene, obj) -> str:
    """The exported node a key point follows: its parent when that is in Exterior or Cockpit, else none."""
    parent = obj.parent
    if parent is None:
        return ""
    exported = {o.name for c in exported_collections(scene) for o in c.objects}
    return parent.name if parent.name in exported else ""


def point_records(scene, physics) -> list:
    """The key points (formats.md §4.1), sorted by name: kind, the node they follow, where they are at rest."""
    out = []
    for obj in sorted((o for o in physics if o.name.startswith("Point.") and o.type == "EMPTY"), key=lambda o: o.name):
        kind = obj.get("point.kind", "Attach")
        tags = [t.strip() for t in str(obj.get("point.tags", "")).split(",") if t.strip()]
        out.append({"name": obj.name[6:], "kind": kind, "node": point_node(scene, obj),
                    "origin": point(_origin(obj)), "rotation": quat(rotation(obj.matrix_world)),
                    "role": obj.get("point.role", "pilot") if kind == "Seat" else "",
                    "side": obj.get("point.side", "L") if kind in ("Grip", "Foot") else "",
                    "seat": obj.get("point.seat", "") if kind in ("Grip", "Foot") else "", "tags": tags})
    return out


def plate_records(scene, physics) -> list:
    """The widget plates (formats.md §4.1), sorted by name: the widget, the node they follow, their centre and
    axes at rest (x along the width, z up, y out of the face), their size and the parts they hide."""
    out = []
    for obj in sorted((o for o in physics if o.name.startswith("Plate.") and o.type == "EMPTY"), key=lambda o: o.name):
        out.append({"name": obj.name[6:], "widget": str(obj.get("plate.widget", "")), "node": point_node(scene, obj),
                    "origin": point(_origin(obj)), "rotation": quat(rotation(obj.matrix_world)),
                    "widthM": _number(obj.get("plate.widthM"), 0.08), "heightM": _number(obj.get("plate.heightM"), 0.08),
                    "hides": plate_hides(obj)})
    return out


def flight_records(scene, physics, tables, params) -> dict:
    by_name = {o.name: o for o in physics}
    centre = by_name["CenterOfMass"]
    flight = {"mass": {"massKg": _number(centre.get("fm.massKg")), "inertia": _r(centre.get("fm.inertia", (0, 0, 0))),
                       "centerOfMass": point(_origin(centre))},
              "surfaces": surface_records(physics), "forces": [], "gear": [], "strikes": [], "lights": [],
              "sounds": []}
    for obj in sorted(physics, key=lambda o: o.name):
        stem, _dot, name = obj.name.partition(".")
        m3 = obj.matrix_world.to_3x3()
        if stem == "Force":
            flight["forces"].append({"name": name, "role": obj.get("fm.role", name), "origin": point(_origin(obj)),
                                     "direction": direction(m3.col[0]),
                                     "fullScaleN": _number(obj.get("fm.fullScaleN"), 1000.0)})
        elif stem == "Gear":
            leg = dict(GEAR_DEFAULTS)
            leg.update({k: v for k, v in _props(obj).items() if k in GEAR_DEFAULTS or k in
                        ("tireRadiusM", "travelM", "staticSagM")})
            leg.update({"name": name, "wheelCenter": point(_origin(obj)), "strutAxis": direction(m3.col[2])})
            leg.setdefault("tireRadiusM", obj.empty_display_size)
            flight["gear"].append(leg)
        elif stem == "Strike" and obj.type == "MESH":
            corners = [Vector(c) for c in obj.bound_box]
            centre_local = sum(corners, Vector()) / 8.0
            size = Vector(obj.dimensions)
            record = {"part": name, "shape": obj.get("fm.shape", "box"),
                      "origin": point(obj.matrix_world @ centre_local), "rotation": quat(rotation(obj.matrix_world))}
            if record["shape"] == "capsule":
                radius = max(size.x, size.y) / 2.0
                record.update({"radiusM": round(radius, 6), "halfHeightM": round(max(size.z / 2.0 - radius, 0.0), 6)})
            else:
                record["shape"] = "box"
                record["halfExtents"] = _r(size / 2.0)
            flight["strikes"].append(record)
        elif stem == "Light":
            light = dict(LIGHT_DEFAULTS)
            light.update(_props(obj))
            color = list(light.get("color", (1.0, 1.0, 1.0)))[:3]
            light.update({"name": name, "kind": light.get("kind", "marker"), "origin": point(_origin(obj)),
                          "direction": direction(m3.col[0]), "color": _r(color, 5)})
            flight["lights"].append(light)
        elif stem == "Sound":
            flight["sounds"].append({
                "name": name, "source": obj.get("snd.source", ""), "channel": obj.get("snd.channel", ""),
                "mode": int(obj.get("snd.mode", 0)), "trigger": _number(obj.get("snd.trigger")),
                "pitch": [list(p) for p in rig.pairs(obj.get("snd.pitch", [0.0, 1.0, 1.0, 1.0]))],
                "volume": [list(p) for p in rig.pairs(obj.get("snd.volume", [0.0, 1.0, 1.0, 1.0]))],
                "origin": point(_origin(obj)), "falloffM": _number(obj.get("snd.falloffM"))})
    flight["points"] = point_records(scene, physics)
    flight["plates"] = plate_records(scene, physics)
    disc = by_name.get("PropellerDisc")
    if disc is not None and disc.get("fm.joint"):
        flight["propeller"] = {"joint": disc["fm.joint"],
                               "radiusM": _number(disc.get("fm.radiusM"), disc.empty_display_size),
                               "blurRpm": _number(disc.get("fm.blurRpm"), 1000.0)}
    eye = by_name["EyePoint"]
    flight["eyePoint"] = {"origin": point(_origin(eye)), "direction": direction(eye.matrix_world.to_3x3().col[0])}
    flight["tables"] = tables
    flight["params"] = {k: v for k, v in sorted(params.items()) if not k.startswith("poh.")}
    flight["axes"] = flightdata.load_axes()
    return flight


# Textures and sounds ---------------------------------------------------------------------------------------------------

def _image_path(image, blend_dir: Path) -> Path:
    return Path(bpy.path.abspath(image.filepath, start=str(blend_dir))).resolve()


def _used_image_files(scene, blend_dir: Path):
    files = {}
    objects = [o for _s, c, _k in glb_collections(scene) for o in c.all_objects]
    for image in checks._used_images(objects):
        files[_image_path(image, blend_dir).name] = image
    return files


def _sd_caps(images: dict, default: int) -> dict:
    """Per image file the sd flavor's largest side: pack.sdMaxPx, or the painter.sdSize of a material
    using it (a texture set given its own sd size; the largest when several use the image)."""
    from .painter import SD_SIZE_PROP
    own = {}
    for material in bpy.data.materials:
        if SD_SIZE_PROP in material and material.use_nodes:
            for node in material.node_tree.nodes:
                if node.type == "TEX_IMAGE" and node.image is not None:
                    for name, image in images.items():
                        if image == node.image:
                            own[name] = max(own.get(name, 0), int(material[SD_SIZE_PROP]))
    return {name: own.get(name, default) for name in images}


def _texture_modes(images: dict) -> dict:
    """{image file: KTX2 mode} for the images of a material given painter.basis (a texture set's own mode)."""
    from .painter import BASIS_PROP
    modes = {}
    for material in bpy.data.materials:
        if BASIS_PROP in material and material.use_nodes:
            for node in material.node_tree.nodes:
                if node.type == "TEX_IMAGE" and node.image is not None:
                    for name, image in images.items():
                        if image == node.image:
                            modes[name] = str(material[BASIS_PROP])
    return dict(sorted(modes.items()))


def _scaled_copy(source: Path, target: Path, max_px: int) -> bool:
    """source copied to target at most max_px on a side; True when it had to be scaled down."""
    image = bpy.data.images.load(str(source), check_existing=False)
    try:
        width, height = image.size
        if max(width, height) > max_px:
            factor = max_px / max(width, height)
            image.scale(max(1, round(width * factor)), max(1, round(height * factor)))
            image.filepath_raw = str(target)
            image.file_format = "PNG"
            image.save()
            return True
        shutil.copyfile(source, target)
        return False
    finally:
        bpy.data.images.remove(image)


def export_content(context, out: Path, blend_dir: Path = None) -> dict:
    scene = context.scene
    blend_dir = Path(blend_dir or Path(bpy.data.filepath).parent)
    findings = checks.run(scene, blend_dir)
    errors = [f for f in findings if f["level"] == "error"]
    if errors:
        raise ExportError(f"the scene has {len(errors)} validation errors: Validate lists them", errors)
    out = Path(out)
    if out.exists():
        if any(out.iterdir()) and not (out / "pack-data.json").is_file():
            raise ExportError(f"{out} isn't empty and isn't an earlier export: choose an empty folder")
        shutil.rmtree(out)
    common = out / "common"
    common.mkdir(parents=True)
    license_id = scene["pack.license"]
    files = {}

    glbs = []
    with tempfile.TemporaryDirectory() as work:
        for stem, collection, _kind in glb_collections(scene):
            nodes = export_glb(context, collection, common / f"{stem}.glb", Path(work))
            glbs.append({"file": f"{stem}.glb", "nodes": nodes})
            files[f"{stem}.glb"] = {"license": license_id}
    joints = joint_records(scene)
    exterior_nodes = {n for g in glbs if g["file"].startswith("exterior") for n in g["nodes"]}
    cockpit_nodes = {n for g in glbs if g["file"] == "cockpit.glb" for n in g["nodes"]}
    for joint in joints:
        if joint["node"] not in (exterior_nodes if joint["mesh"] == "exterior" else cockpit_nodes):
            raise ExportError(f"joint {joint['node']} is not a node of its {joint['mesh']} GLB")

    physics = checks._physics(scene)
    tables, params, _problems = flightdata.load()
    flight = flight_records(scene, physics, tables, params)
    if "propeller" in flight and flight["propeller"]["joint"] not in {j["node"] for j in joints}:
        raise ExportError(f"PropellerDisc's fm.joint {flight['propeller']['joint']} is not a joint of the pack")

    # Liveries: the default (the scene's images' folder) first, then the others, each a full set.
    images = _used_image_files(scene, blend_dir)
    textures = blend_dir / "textures"
    liveries = []
    if images:
        default = _image_path(next(iter(images.values())), blend_dir).parent.name
        liveries = [default] + sorted(p.name for p in textures.iterdir() if p.is_dir() and p.name != default)
    # The sd flavor always; hd only when wanted and when some texture is larger than its sd copy.
    caps = _sd_caps(images, int(scene.get("pack.sdMaxPx", SD_MAX_PX)))
    scaled = False
    for livery in liveries:
        folder = out / "sd" / "textures" / livery
        folder.mkdir(parents=True, exist_ok=True)
        for name in sorted(images):
            scaled |= _scaled_copy(textures / livery / name, folder / name, caps[name])
    flavors, hd_skipped = ["sd"], None
    if not bool(scene.get(HD_PROP, True)):
        hd_skipped = f"{HD_PROP} is off"
    elif not scaled:
        hd_skipped = "no texture is larger than its sd size"
    else:
        flavors.append("hd")
        for livery in liveries:
            folder = out / "hd" / "textures" / livery
            folder.mkdir(parents=True, exist_ok=True)
            for name in sorted(images):
                shutil.copyfile(textures / livery / name, folder / name)
    for livery in liveries:
        for name, image in images.items():
            tagged = image.get("src.license") if livery == liveries[0] else None
            files[f"textures/{livery}/{name}"] = {"license": tagged or license_id}

    # Sounds, each with its sidecar's license and credit.
    for sound in flight["sounds"]:
        source = sound["source"]
        if not source or source.startswith("app:") or f"sounds/{source}" in files:
            continue
        (common / "sounds").mkdir(exist_ok=True)
        shutil.copyfile(blend_dir / "sounds" / source, common / "sounds" / source)
        sidecar = json.loads((blend_dir / "sounds" / f"{source}.license.json").read_text(encoding="utf-8"))
        files[f"sounds/{source}"] = {k: sidecar[k] for k in ("license", "author", "source", "licenseNote")
                                     if sidecar.get(k)}

    data = {"formatVersion": FORMAT_VERSION, "pack": scene.get("pack.id") or Path(bpy.data.filepath).stem,
            "license": license_id, "flavors": flavors, "liveries": liveries, "partGroups": part_groups(scene),
            "glb": [g["file"] for g in glbs], "rig": joints, "flight": flight, "files": files,
            "warnings": [f["message"] for f in findings if f["level"] == "warning"]}
    modes = _texture_modes(images)
    if modes:
        data["textureModes"] = modes
    if hd_skipped:
        data["hdSkipped"] = hd_skipped
    (out / "pack-data.json").write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    return data
