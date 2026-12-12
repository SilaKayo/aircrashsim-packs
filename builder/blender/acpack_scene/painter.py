# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The Substance Painter round trip (blender-scene.md §5.1): the scene's meshes out to Painter, its textures back.

    painter/                     beside the .blend
      <id>_low.fbx               Exterior and Cockpit, part groups and hidden parts included, triangulated; every mesh
                                 named <name>_low, every material a texture set
      <id>_high.fbx              the meshes of the Bake.High collection (named <low name>_high), when it has any
      <id>.painter.json          what Painter needs: the files, the texture sets, the liveries, the normal format
      aircraft-pack-export.json  the export preset: per texture set <Material>_BaseColor (opacity in alpha),
                                 <Material>_Normal (OpenGL) and <Material>_ORM (occlusion, roughness, metallic)
      source/<Set>_BaseColor.png the source look baked onto the new UVs by Unwrap for Painter: the project's Base layers
      <id>.spp                   Painter's project, made from <id>_low.fbx

Each livery is a root layer group Livery.<livery> in every texture set, the source look's Base layer at the bottom of
the first livery's; layers outside the Livery.* groups are shared by every livery. Painter exports one livery at a
time into textures/<livery>/, the other Livery.* groups hidden. Load Painter Textures then wires every material to its
three files there.
"""

import json
import re
import shutil
from pathlib import Path

import bpy

from . import layout

FOLDER = "painter"
SOURCE = "source"
SIZE_PROP = "painter.size"  # on a material: its texture set's size in Painter, set by Unwrap for Painter
SD_SIZE_PROP = "painter.sdSize"  # on a material: its textures' largest side in the sd flavor
BASIS_PROP = "painter.basis"  # on a material: its textures' KTX2 mode (etc1s, uastc) in place of their roles'
BASIS_MODES = ("etc1s", "uastc")
MAPS = ("BaseColor", "Normal", "ORM")
PRESET = Path(__file__).with_name("painter-export-preset.json")
PRESET_NAME = "aircraft-pack-export.json"
HIGH_COLLECTION = "Bake.High"
NORMAL_FORMAT = "OpenGL"
LOW, HIGH = "_low", "_high"
# Texture set names become file names
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.\-]+$")
GLTF_OUTPUT = "glTF Material Output"
# A livery's root layer group in Painter: Livery.<livery>
LIVERY_PREFIX = "Livery."


class PainterError(ValueError):
    pass


def pack_id(scene) -> str:
    return scene.get("pack.id") or Path(bpy.data.filepath).stem


def liveries(scene) -> list:
    """The liveries painted in Painter: scene property painter.liveries (names separated by spaces or commas), else
    just "default". The first is the default livery. Each is a root layer group Livery.<livery> in every texture
    set (livery_group)."""
    names = str(scene.get("painter.liveries") or "").replace(",", " ").split()
    return names or ["default"]


def livery_group(livery: str) -> str:
    """The livery's root layer group in Painter."""
    return LIVERY_PREFIX + livery


def low_meshes(scene) -> list:
    """The meshes of Exterior and Cockpit (not the LOD copies), part groups and hidden parts included."""
    out = []
    for collection in scene.collection.children:
        if collection.name in layout.EXPORTED:
            out += [obj for obj in collection.all_objects if obj.type == "MESH" and obj not in out]
    return out


def high_meshes(scene) -> list:
    collection = bpy.data.collections.get(HIGH_COLLECTION)
    return [obj for obj in collection.all_objects if obj.type == "MESH"] if collection else []


def texture_sets(meshes) -> list:
    return sorted({slot.material.name for obj in meshes for slot in obj.material_slots if slot.material})


def _renamed(objects, suffix):
    """Each object's name with the suffix added, for Painter's bake match by mesh name; (object, old name) pairs to
    put back."""
    taken = {obj.name for obj in bpy.data.objects}
    clashes = [obj.name for obj in objects if obj.name + suffix in taken]
    if clashes:
        raise PainterError(f"objects named {suffix} already exist: {', '.join(n + suffix for n in clashes[:5])}")
    renamed = []
    for obj in objects:
        renamed.append((obj, obj.name))
        obj.name = obj.name + suffix
    return renamed


def _export_fbx(context, collections, objects, path: Path, suffix: str):
    from .export import exposed
    renamed = []
    try:
        if suffix:
            renamed = _renamed(objects, suffix)
        with exposed(context, collections, objects):
            bpy.ops.export_scene.fbx(
                filepath=str(path), check_existing=False, use_selection=True, object_types={"MESH"},
                use_mesh_modifiers=True, use_triangles=True, mesh_smooth_type="FACE", add_leaf_bones=False,
                path_mode="STRIP", embed_textures=False, use_custom_props=False, bake_anim=False)
    finally:
        for obj, name in reversed(renamed):
            obj.name = name


def base_images(folder: Path, sets) -> dict:
    """Per texture set its source look baked by Unwrap for Painter (source/<Set>_BaseColor.png), relative to the
    painter folder: the project's Base layers."""
    return {name: f"{SOURCE}/{name}_BaseColor.png" for name in sets
            if (folder / SOURCE / f"{name}_BaseColor.png").is_file()}


def send(context, blend_dir: Path) -> dict:
    """painter/<id>_low.fbx, <id>_high.fbx when Bake.High has meshes, the sidecar and the export preset. Returns the
    sidecar with the warnings (meshes without UVs or materials)."""
    scene = context.scene
    meshes = low_meshes(scene)
    if not meshes:
        raise PainterError("no meshes in Exterior or Cockpit")
    sets = texture_sets(meshes)
    unsafe = [name for name in sets if not SAFE_NAME.match(name)]
    if unsafe:
        raise PainterError(f"material names become file names; use letters, digits, '_', '.', '-': {unsafe[:5]}")
    names = liveries(scene)
    unsafe = [name for name in names if not SAFE_NAME.match(name)]
    if unsafe:
        raise PainterError(f"livery names become folder names; use letters, digits, '_', '.', '-': {unsafe[:5]}")
    warnings = [f"{obj.name}: no UV map; Painter needs one" for obj in meshes if not obj.data.uv_layers]
    warnings += [f"{obj.name}: no material; Painter gives it a default texture set" for obj in meshes
                 if not any(slot.material for slot in obj.material_slots)]

    root = pack_id(scene)
    folder = blend_dir / FOLDER
    folder.mkdir(exist_ok=True)
    collections = [c for c in scene.collection.children if c.name in layout.EXPORTED]
    _export_fbx(context, collections, meshes, folder / f"{root}{LOW}.fbx", LOW)
    high = high_meshes(scene)
    high_file = None
    if high:
        low_names = {obj.name for obj in meshes}
        unmatched = [obj.name for obj in high if not obj.name.endswith(HIGH) or obj.name[:-len(HIGH)] not in low_names]
        if unmatched:
            warnings.append(f"{HIGH_COLLECTION}: no low mesh matches {', '.join(unmatched[:5])} (<low name>{HIGH})")
        high_file = f"{root}{HIGH}.fbx"
        _export_fbx(context, [bpy.data.collections[HIGH_COLLECTION]], high, folder / high_file, "")
    elif (folder / f"{root}{HIGH}.fbx").exists():
        (folder / f"{root}{HIGH}.fbx").unlink()
    shutil.copyfile(PRESET, folder / PRESET_NAME)

    sidecar = {
        "mesh": f"{root}{LOW}.fbx", "high": high_file, "project": f"{root}.spp", "normalFormat": NORMAL_FORMAT,
        "exportPreset": PRESET_NAME, "textureSets": sets, "liveries": names,
        "liveryGroups": {name: livery_group(name) for name in names},
        "textures": "../textures/<livery>/", "maps": [f"<textureSet>_{m}.png" for m in MAPS],
        "baseImages": base_images(folder, sets), "baseGroup": livery_group(names[0]),
        "resolutions": {name: int(bpy.data.materials[name][SIZE_PROP]) for name in sets
                        if SIZE_PROP in bpy.data.materials[name]},
    }
    (folder / f"{root}.painter.json").write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")
    return {**sidecar, "folder": str(folder), "meshes": len(meshes), "warnings": warnings}


# Load Painter Textures --------------------------------------------------------------------------------------------------

def _image(path: Path, color_space: str):
    for image in bpy.data.images:
        if image.filepath and Path(bpy.path.abspath(image.filepath)).resolve() == path.resolve():
            image.reload()
            break
    else:
        image = bpy.data.images.load(str(path))
    image.colorspace_settings.name = color_space
    if bpy.data.filepath:
        try:
            image.filepath = bpy.path.relpath(str(path))
        except ValueError:  # another drive
            pass
    return image


def _transparent(image) -> bool:
    if image.channels < 4:
        return False
    import numpy as np
    pixels = np.empty(len(image.pixels), dtype=np.float32)
    image.pixels.foreach_get(pixels)
    return bool(pixels[3::4].min() < 254.5 / 255.0)


def _gltf_output_group():
    """The node group Blender's glTF exporter reads the occlusion from."""
    group = bpy.data.node_groups.get(GLTF_OUTPUT)
    if group is None:
        group = bpy.data.node_groups.new(GLTF_OUTPUT, "ShaderNodeTree")
        group.interface.new_socket("Occlusion", in_out="INPUT", socket_type="NodeSocketFloat")
        group.nodes.new("NodeGroupInput")
    return group


def wire(material, files: dict, uv_map: str):
    """The material's Principled BSDF fed from the livery's files: BaseColor (sRGB; its alpha when it has
    transparency), Normal (Non-Color, through a Normal Map node), ORM (Non-Color: G roughness, B metallic, R
    occlusion for the glTF exporter). Every other node but the BSDF and the output goes; the BSDF's own values stay
    for the inputs left unlinked (emission, IOR)."""
    material.use_nodes = True
    tree = material.node_tree
    nodes, links = tree.nodes, tree.links
    bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    output = next((n for n in nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
    for node in list(nodes):
        if node not in (bsdf, output):
            nodes.remove(node)
    if bsdf is None:
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    if output is None:
        output = nodes.new("ShaderNodeOutputMaterial")
    bsdf.location, output.location = (0, 0), (300, 0)
    if not any(link.to_node == output for link in links):
        links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])

    color = nodes.new("ShaderNodeTexImage")
    color.image = _image(files["BaseColor"], "sRGB")
    color.location = (-600, 300)
    links.new(color.outputs["Color"], bsdf.inputs["Base Color"])
    transparent = _transparent(color.image)
    if transparent:
        links.new(color.outputs["Alpha"], bsdf.inputs["Alpha"])
    bsdf.inputs["Alpha"].default_value = 1.0
    material.surface_render_method = "BLENDED" if transparent else "DITHERED"

    if "Normal" in files:
        normal = nodes.new("ShaderNodeTexImage")
        normal.image = _image(files["Normal"], "Non-Color")
        normal.location = (-600, -300)
        normal_map = nodes.new("ShaderNodeNormalMap")
        normal_map.uv_map = uv_map
        normal_map.location = (-250, -300)
        links.new(normal.outputs["Color"], normal_map.inputs["Color"])
        links.new(normal_map.outputs["Normal"], bsdf.inputs["Normal"])

    if "ORM" in files:
        orm = nodes.new("ShaderNodeTexImage")
        orm.image = _image(files["ORM"], "Non-Color")
        orm.location = (-600, 0)
        split = nodes.new("ShaderNodeSeparateColor")
        split.location = (-250, 0)
        links.new(orm.outputs["Color"], split.inputs["Color"])
        links.new(split.outputs["Green"], bsdf.inputs["Roughness"])
        links.new(split.outputs["Blue"], bsdf.inputs["Metallic"])
        gltf = nodes.new("ShaderNodeGroup")
        gltf.node_tree = _gltf_output_group()
        gltf.location = (0, -400)
        links.new(split.outputs["Red"], gltf.inputs["Occlusion"])


def _all_meshes(scene) -> list:
    out = []
    for collection in layout.exported_collections(scene):
        out += [obj for obj in collection.objects if obj.type == "MESH" and obj not in out]
    return out


def load_textures(scene, blend_dir: Path, livery: str = "") -> dict:
    """Every material of the exported meshes (LOD copies included) wired to textures/<livery>/<Material>_*.png
    (livery: by default the first of painter.liveries). A material without its BaseColor file is left as it was.
    Livery folders not in painter.liveries are reported: the exporter would ship them as liveries."""
    livery = livery or liveries(scene)[0]
    folder = blend_dir / "textures" / livery
    if not folder.is_dir():
        raise PainterError(f"no textures/{livery}/ beside the .blend: export the livery from Painter first")
    meshes = _all_meshes(scene)
    uv_maps = {}
    for obj in meshes:
        for slot in obj.material_slots:
            if slot.material and obj.data.uv_layers:
                uv_maps.setdefault(slot.material.name, obj.data.uv_layers[0].name)
    wired, missing, partial = [], [], []
    for name in texture_sets(meshes):
        files = {m: folder / f"{name}_{m}.png" for m in MAPS}
        files = {m: path for m, path in files.items() if path.is_file()}
        if "BaseColor" not in files:
            missing.append(name)
            continue
        if len(files) < len(MAPS):
            partial.append(f"{name}: no {', '.join(m for m in MAPS if m not in files)}")
        wire(bpy.data.materials[name], files, uv_maps.get(name, ""))
        wired.append(name)
    textures = blend_dir / "textures"
    known = set(liveries(scene))
    stale = sorted(p.name for p in textures.iterdir() if p.is_dir() and p.name not in known)
    return {"livery": livery, "wired": wired, "missing": missing, "partial": partial, "staleLiveries": stale}
