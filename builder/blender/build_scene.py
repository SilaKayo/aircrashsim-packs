# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Builds a prepared-aircraft scene (docs/blender-scene.md) from a scene plan (acpack/flightgear/plan.py).

    blender --background --factory-startup --python build_scene.py -- scene-plan.json out.blend

Reads only the plan and the images it names; image paths are stored relative to the .blend.
"""

import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix

COLLECTIONS = ("Exterior", "Cockpit", "Physics", "Reference")


def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0
    collections = {}
    for name in COLLECTIONS:
        collection = bpy.data.collections.new(name)
        scene.collection.children.link(collection)
        collections[name] = collection
    return collections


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
        flat = [c for uv in record["uvs"] for c in uv]
        layer.data.foreach_set("uv", flat)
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


def main():
    argv = sys.argv[sys.argv.index("--") + 1:]
    plan_path, blend_path = Path(argv[0]).resolve(), Path(argv[1]).resolve()
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if plan.get("formatVersion") != 1:
        raise SystemExit(f"scene plan format {plan.get('formatVersion')} unknown")
    collections = reset_scene()
    base = plan_path.parent
    materials = [make_material(record, base) for record in plan["materials"]]

    objects = {}
    for record in plan["objects"]:
        name = record["name"]
        data = make_mesh(name, record["mesh"], materials) if "mesh" in record else None
        obj = bpy.data.objects.new(name, data)
        if data is None:
            obj.empty_display_type = record["display"]
            obj.empty_display_size = record["size"]
        collections[record["collection"]].objects.link(obj)
        obj.matrix_world = Matrix(record["matrix"])
        for key, value in record["props"].items():
            obj[key] = value
        if record["parent"]:
            parent = objects[record["parent"]]
            obj.parent = parent
            obj.matrix_parent_inverse = parent.matrix_world.inverted()
        if record.get("hidden"):
            obj.hide_set(True)
            obj.hide_render = True
        if obj.name != name:
            raise SystemExit(f"name clash: {name} became {obj.name}")
        objects[name] = obj

    collections["Physics"].hide_render = True
    collections["Reference"].hide_render = True
    bpy.context.view_layer.layer_collection.children["Reference"].hide_viewport = True
    for name, text in plan["texts"].items():
        block = bpy.data.texts.new(name)
        block.write(text)
    notes = bpy.data.texts.new("upstream.txt")
    notes.write(f"{plan['upstream']['repo']} at {plan['upstream']['commit']}\n")

    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path), relative_remap=True, compress=True)
    bpy.ops.file.make_paths_relative()
    bpy.ops.wm.save_mainfile(compress=True)
    print(f"built {blend_path.name}: {len(objects)} objects, {len(materials)} materials")


main()
