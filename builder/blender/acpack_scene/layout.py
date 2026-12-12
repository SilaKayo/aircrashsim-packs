# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The prepared scene's collections and objects (docs/blender-scene.md): built from records, by the FlightGear
importer's build_scene.py and by the add-on's Prepare scene.

A record is {name, collection, parent, matrix (4 rows), props, hidden, and mesh or display + size}, as
acpack/flightgear/plan.py writes them.
"""

import json
import math
import re
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

COLLECTIONS = ("Exterior", "Cockpit", "Physics", "Reference")
OWN_LICENSE = "LicenseRef-KayoGames"
# A symmetric section's analytic polar (formats.md §4.1): the starting point for a stabilizer or a fin, as the
# FlightGear importer's plan.py TAIL_POLAR.
TAIL_POLAR = {"liftSlopePerDeg": 0.11, "zeroLiftAlphaDeg": 0.0, "stallAlphaDeg": 16.0, "postStallLiftFraction": 0.5,
              "postStallWidthDeg": 12.0, "profileCd": 0.01, "postStallCd": 1.2, "oswald": 0.8, "cm0": 0.0}
EXPORTED = ("Exterior", "Cockpit")
FORWARD = Vector((0.0, -1.0, 0.0))  # the nose points towards -Y
UP = Vector((0.0, 0.0, 1.0))
PORT = Vector((1.0, 0.0, 0.0))


# A pack id (docs/formats.md §2), as the builder's acpack/ids.py has it: the add-on is installed without the builder.
PACK_ID_PATTERN = r"[A-Za-z][A-Za-z0-9_]*"


def is_pack_id(value) -> bool:
    return isinstance(value, str) and re.fullmatch(PACK_ID_PATTERN, value) is not None


def suggest_pack_id(name: str) -> str:
    """A file or folder name as a pack id: upper case, every run of other characters one _ (c172p → C172P)."""
    return re.sub(r"[^A-Za-z0-9]+", "_", name or "").strip("_").upper()


def frame(x_axis, z_hint, origin) -> Matrix:
    """A world matrix whose local X is `x_axis`, with Z leaning on `z_hint`; right-handed."""
    x = Vector(x_axis).normalized()
    y = Vector(z_hint).cross(x)
    if y.length < 1e-6:
        y = (PORT if abs(x.x) < 0.9 else FORWARD).cross(x)
    y.normalize()
    z = x.cross(y)
    m = Matrix((x, y, z)).transposed().to_4x4()
    m.translation = Vector(origin)
    return m


def ensure_collections(scene) -> dict:
    """The four collections under the scene, created if missing; metric units at scale 1."""
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0
    collections = {}
    for name in COLLECTIONS:
        collection = bpy.data.collections.get(name) or bpy.data.collections.new(name)
        if name not in scene.collection.children:
            scene.collection.children.link(collection)
        collections[name] = collection
    collections["Physics"].hide_render = True
    collections["Reference"].hide_render = True
    return collections


def exported_collections(scene):
    """Exterior, its LOD copies and Cockpit, with their part-group children."""
    out = []
    for collection in scene.collection.children:
        if collection.name in EXPORTED or collection.name.startswith("Exterior.LOD"):
            out.append(collection)
            out.extend(collection.children_recursive)
    return out


def make_material(record, base: Path):
    material = bpy.data.materials.new(record["name"])
    material.use_nodes = True
    material.use_backface_culling = not record["twoSided"]
    nodes = material.node_tree.nodes
    bsdf = nodes.get("Principled BSDF")
    color = record["color"]
    bsdf.inputs["Base Color"].default_value = (color[0], color[1], color[2], 1.0)
    bsdf.inputs["Roughness"].default_value = record["roughness"]
    bsdf.inputs["Alpha"].default_value = color[3]
    if any(record["emission"]):
        bsdf.inputs["Emission Color"].default_value = (*record["emission"], 1.0)
        bsdf.inputs["Emission Strength"].default_value = 1.0
    if record["image"]:
        image_path = base / record["image"]
        image = bpy.data.images.get(image_path.name) or bpy.data.images.load(str(image_path), check_existing=True)
        if record.get("imageLicense"):
            image["src.license"] = record["imageLicense"]
        texture = nodes.new("ShaderNodeTexImage")
        texture.image = image
        texture.location = (-400, 200)
        links = material.node_tree.links
        links.new(texture.outputs["Color"], bsdf.inputs["Base Color"])
        if image.depth in (32, 64) or image.channels == 4:
            links.new(texture.outputs["Alpha"], bsdf.inputs["Alpha"])
    if color[3] < 0.999 or record["image"]:
        material.surface_render_method = "BLENDED" if color[3] < 0.999 else "DITHERED"
    return material


def make_mesh(name, record, materials):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(v) for v in record["vertices"]], [], [tuple(f) for f in record["faces"]])
    if record["uvs"]:
        layer = mesh.uv_layers.new(name="UVMap")
        layer.data.foreach_set("uv", [c for uv in record["uvs"] for c in uv])
    if record["materials"]:
        used = sorted(set(record["materials"]))
        slot = {index: n for n, index in enumerate(used)}
        for index in used:
            mesh.materials.append(materials[index])
        mesh.polygons.foreach_set("material_index", [slot[i] for i in record["materials"]])
    if record["smooth"]:
        mesh.polygons.foreach_set("use_smooth", record["smooth"])
        if any(record["smooth"]):
            mesh.set_sharp_from_angle(angle=math.radians(record["creaseDeg"]))
    mesh.validate(clean_customdata=False)
    mesh.update()
    return mesh


def build_objects(records, collections: dict, materials=()) -> dict:
    """Objects from records, parents before children. Returns {name: object}; refuses a name already taken."""
    objects = {}
    for record in records:
        name = record["name"]
        data = make_mesh(name, record["mesh"], materials) if "mesh" in record else None
        obj = bpy.data.objects.new(name, data)
        if obj.name != name:
            bpy.data.objects.remove(obj)
            raise ValueError(f"name clash: an object named {name} already exists")
        if data is None:
            obj.empty_display_type = record["display"]
            obj.empty_display_size = record["size"]
        collections[record["collection"]].objects.link(obj)
        obj.matrix_world = Matrix(record["matrix"])
        for key, value in record["props"].items():
            obj[key] = value
        if record.get("parent"):
            parent = objects.get(record["parent"]) or bpy.data.objects[record["parent"]]
            obj.parent = parent
            obj.matrix_parent_inverse = parent.matrix_world.inverted()
        if record.get("hidden"):
            obj.hide_set(True)
            obj.hide_render = True
        objects[name] = obj
    return objects


def box(half):
    hx, hy, hz = half
    vertices = [(sx * hx, sy * hy, sz * hz) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
    faces = [[0, 1, 3, 2], [4, 6, 7, 5], [0, 4, 5, 1], [2, 3, 7, 6], [0, 2, 6, 4], [1, 5, 7, 3]]
    return {"vertices": vertices, "faces": faces, "uvs": [], "materials": [], "smooth": [], "creaseDeg": 30.0}


def _rows(m: Matrix):
    return [list(row) for row in m]


def stub_records() -> list:
    """The Physics objects of a new scene, at a light single's typical places, to be moved onto the aircraft.
    The properties are the FlightGear importer's (plan.py add_layout), with neutral values."""
    g = 9.80665
    mass = 1000.0
    records = [
        {"name": "CenterOfMass", "collection": "Physics", "matrix": _rows(frame(FORWARD, UP, (0, 0, 0))),
         "props": {"fm.massKg": mass, "fm.inertia": [1300.0, 1800.0, 2700.0]}, "display": "PLAIN_AXES", "size": 0.3},
        {"name": "Force.Weight", "collection": "Physics", "matrix": _rows(frame((0, 0, -1), FORWARD, (0, 0, 0))),
         "props": {"fm.role": "Weight", "fm.fullScaleN": round(mass * g, 1)}, "display": "ARROWS", "size": 0.6},
        {"name": "Force.Thrust", "collection": "Physics", "matrix": _rows(frame(FORWARD, UP, (0, -2.2, 0))),
         "props": {"fm.role": "Thrust", "fm.fullScaleN": round(mass * g * 0.3, 1)}, "display": "ARROWS", "size": 0.6},
        {"name": "Force.Drag", "collection": "Physics", "matrix": _rows(frame(-FORWARD, UP, (0, 0, 0.5))),
         "props": {"fm.role": "Drag", "fm.fullScaleN": round(mass * g * 0.3, 1)}, "display": "ARROWS", "size": 0.6},
        {"name": "EyePoint", "collection": "Physics", "matrix": _rows(frame(FORWARD, UP, (0.3, -0.4, 0.6))),
         "props": {}, "display": "ARROWS", "size": 0.3},
        {"name": "PropellerDisc", "collection": "Physics", "matrix": _rows(frame(PORT, UP, (0, -2.3, 0))),
         "props": {"fm.joint": "", "fm.blurRpm": 1000.0, "fm.radiusM": 0.95}, "display": "CIRCLE", "size": 0.95},
    ]
    for name, position, steer, brake in (("Nose", (0, -1.5, -1.0), 1, -1), ("MainL", (1.1, 0.3, -1.0), 0, 0),
                                         ("MainR", (-1.1, 0.3, -1.0), 0, 1)):
        records.append({"name": f"Gear.{name}", "collection": "Physics", "matrix": _rows(frame(FORWARD, UP, position)),
                        "props": {"fm.tireRadiusM": 0.2, "fm.travelM": 0.2, "fm.staticSagM": 0.05,
                                  "fm.dampingRatio": 0.5, "fm.steer": steer, "fm.maxSteerDeg": 10.0 if steer else 0.0,
                                  "fm.brakeChannel": brake, "fm.frictionMu": 0.8, "fm.rollingResistance": 0.02},
                        "display": "SPHERE", "size": 0.2})

    def surface(name, origin, fin, area, panels):
        wing = name == "Wing"
        matrix = frame(FORWARD, -PORT if fin else UP, origin)
        props = {"fm.incidenceDeg": 0.0, "fm.dynamicPressureRatio": 1.0 if wing else 0.9,
                 "fm.downwashRetained": 1.0 if wing else 0.5, "fm.sweepDeg": 0.0, "fm.aspectRatioOverride": 0.0,
                 "fm.polar": "analytic", "fm.areaM2": area}
        # Analytic until the scene has its wing's tables (fm.tables.json wing.cl, wing.cd): then fm.polar "wing".
        props.update({f"fm.polar.{field}": value for field, value in TAIL_POLAR.items()})
        records.append({"name": f"Surface.{name}", "collection": "Physics", "matrix": _rows(matrix),
                        "props": props, "display": "ARROWS", "size": 0.5})
        for panel, offset, half, modulator in panels:
            m = matrix.copy()
            m.translation = matrix @ Vector(offset)
            records.append({"name": f"Panel.{panel}", "collection": "Physics", "parent": f"Surface.{name}",
                            "matrix": _rows(m), "mesh": box(half),
                            "props": {"fm.chordFraction": 0.25, "fm.modulator": modulator,
                                      "fm.controlAlphaEffectiveness": 0.5, "fm.fullScaleN": round(mass * g * 0.5, 1)}})

    # Offsets in each surface's own axes: X forward, Y to port (up the span for the fin).
    surface("Wing", (0, 0, 1.0), False, 16.2,
            [(f"WingInner{s}", (0, sign * 1.9, 0), (0.75, 1.3, 0.02), "surface.flaps") for s, sign in (("L", 1), ("R", -1))]
            + [(f"WingOuter{s}", (0, sign * 4.35, 0), (0.75, 1.15, 0.02), f"surface.aileron{s}")
               for s, sign in (("L", 1), ("R", -1))])
    surface("Stabilizer", (0, 4.5, 0.3), False, 3.4,
            [(f"Stabilizer{s}", (0, sign * 0.8, 0), (0.4, 0.8, 0.02), "surface.elevator") for s, sign in (("L", 1), ("R", -1))])
    surface("Fin", (0, 4.7, 0.9), True, 1.7, [("Fin", (0, 0, 0), (0.5, 0.6, 0.02), "surface.rudder")])
    return records


def prepare_scene(scene) -> list:
    """Collections, units, objects left in the scene's root moved to Exterior, the Physics stubs that are
    missing, and the flight model's text blocks and the pack's license (ours) when not set. Returns the names of the
    stubs created."""
    collections = ensure_collections(scene)
    if not scene.get("pack.license"):
        scene["pack.license"] = OWN_LICENSE
    for name in ("fm.tables.json", "fm.params.json"):
        if name not in bpy.data.texts:
            bpy.data.texts.new(name).write("{}\n")
    if "fm.axes.json" not in bpy.data.texts:
        from .flightdata import default_axes
        bpy.data.texts.new("fm.axes.json").write(json.dumps(default_axes({}), indent=2) + "\n")
    if not scene.get("pack.id"):
        scene["pack.id"] = suggest_pack_id(Path(bpy.data.filepath).stem) if bpy.data.filepath else "Aircraft"
    for obj in list(scene.collection.objects):
        collections["Exterior"].objects.link(obj)
        scene.collection.objects.unlink(obj)
    missing = [r for r in stub_records() if r["name"] not in bpy.data.objects]
    build_objects(missing, collections)
    return [r["name"] for r in missing]
