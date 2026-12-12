# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Unwrap for Painter (blender-scene.md §5.2): a source model's many materials grouped into a few texture sets, each
set given one non-overlapping UV layout, and optionally the model's look as its source showed it baked onto it.

The text block painter.sets.json names the sets, in order, with the material names each takes (fnmatch patterns,
case ignored; the first set that matches wins):

    {"Glass": ["*glass*"], "Instruments": {"materials": ["asi.*", "alt.*"], "size": 4096, "sdSize": 2048,
     "basis": "uastc"}, "Fuselage": ["fuselage.*", "tail.*"]}

A set given a size of its own is baked at it, and its texture set in Painter takes it (the sidecar's resolutions);
the others take the operator's size. A set's sdSize, kept on its material as painter.sdSize, replaces
pack.sdMaxPx for its textures in the sd flavor. A set's basis (etc1s or uastc), kept on its material as
painter.basis, is the KTX2 mode of all its textures in the pack, in place of each map's own (formats.md §3.1).

For every set not done yet (its meshes still wear other materials):

1. each mesh's first UV map becomes its second, named Source, and a new first map, UVMap, is made;
2. the set's faces are unwrapped (Smart UV Project), their islands scaled to one texel density and packed into 0..1,
   and the overlaps the unwrap leaves separated;
3. with bake, the source materials' base colour (their images read through Source) is baked onto UVMap into
   painter/source/<Set>_BaseColor.png, and copied to textures/<default livery>/<Set>_BaseColor.png;
4. the meshes' materials are replaced by one material per set, named after it, wearing that image, or without the
   bake the sources' mean colour.

Folders of textures/ that no exported mesh uses any more (a FlightGear import's textures/upstream) move to
painter/source/, where they stay the bake's inputs.
"""

import fnmatch
import json
import math
import shutil
import time
from pathlib import Path

import bpy

from . import layout, licenses, painter

SETS_TEXT = "painter.sets.json"
SOURCE_UV = "Source"
PAINT_UV = "UVMap"
ANGLE_LIMIT_DEG = 66.0
MARGIN = 0.004  # of the texture's side: 8 px at 2048


class UnwrapError(ValueError):
    pass


SIZES = (512, 1024, 2048, 4096, 8192)


def _parse_sets() -> tuple:
    """({set: [patterns]}, {set: size}, {set: sd size}, {set: basis}) from painter.sets.json, in order. A set is a
    list of patterns, or {"materials": [patterns], "size": px, "sdSize": px, "basis": mode} for its own settings."""
    text = bpy.data.texts.get(SETS_TEXT)
    if text is None:
        raise UnwrapError(f"no {SETS_TEXT} text block: name the texture sets and the materials each takes")
    try:
        raw = json.loads(text.as_string())
    except json.JSONDecodeError as error:
        raise UnwrapError(f"{SETS_TEXT}: {error}") from None
    if not isinstance(raw, dict) or not raw:
        raise UnwrapError(f"{SETS_TEXT}: an object of set names, each with a list of material patterns")
    sets, sizes, sd, basis = {}, {}, {}, {}
    for name, value in raw.items():
        if not painter.SAFE_NAME.match(name):
            raise UnwrapError(f"{SETS_TEXT}: set {name!r} becomes file names; use letters, digits, '_', '.', '-'")
        patterns = value.get("materials") if isinstance(value, dict) else value
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            raise UnwrapError(f"{SETS_TEXT}: set {name}'s patterns are a list of strings")
        for key, into in (("size", sizes), ("sdSize", sd)):
            if isinstance(value, dict) and key in value:
                if value[key] not in SIZES:
                    raise UnwrapError(f"{SETS_TEXT}: set {name}'s {key} is one of {', '.join(map(str, SIZES))}")
                into[name] = value[key]
        if isinstance(value, dict) and "basis" in value:
            if value["basis"] not in painter.BASIS_MODES:
                raise UnwrapError(f"{SETS_TEXT}: set {name}'s basis is one of {', '.join(painter.BASIS_MODES)}")
            basis[name] = value["basis"]
        sets[name] = patterns
    return sets, sizes, sd, basis


def read_sets() -> dict:
    """{set: [patterns]} from painter.sets.json, in order."""
    return _parse_sets()[0]


def read_sizes() -> dict:
    """{set: px} for the sets of painter.sets.json given a size of their own."""
    return _parse_sets()[1]


def suggest_sets(scene) -> dict:
    """A starting painter.sets.json: one set per material-name prefix (the part before the first '.', which for a
    FlightGear import is the model file), to be merged by hand into a few sets."""
    prefixes = {}
    for obj in painter.low_meshes(scene):
        for slot in obj.material_slots:
            if slot.material:
                prefix = slot.material.name.split(".")[0]
                name = "".join(c if painter.SAFE_NAME.match(c) else "_" for c in prefix) or "Main"
                prefixes.setdefault(name, f"{prefix}.*" if "." in slot.material.name else prefix)
    return {name: [pattern] for name, pattern in sorted(prefixes.items())}


def set_of(material_name: str, sets: dict):
    lowered = material_name.lower()
    if material_name in sets:
        return material_name
    for name, patterns in sets.items():
        if any(fnmatch.fnmatchcase(lowered, p.lower()) for p in patterns):
            return name
    return None


def plan(scene, sets: dict) -> dict:
    """{"sets": {set: [objects]}, "done": [sets already merged], "unmatched": [materials], "bare": [meshes]}."""
    members = {name: [] for name in sets}
    unmatched, bare = set(), []
    for obj in painter.low_meshes(scene):
        materials = [slot.material for slot in obj.material_slots if slot.material]
        if not materials:
            bare.append(obj.name)
        for material in materials:
            name = set_of(material.name, sets)
            if name is None:
                unmatched.add(material.name)
            elif obj not in members[name]:
                members[name].append(obj)
    done = [name for name, objects in members.items()
            if objects and all(slot.material is None or slot.material.name in sets
                               for obj in objects for slot in obj.material_slots)]
    return {"sets": members, "done": done, "unmatched": sorted(unmatched), "bare": bare}


# UV maps -----------------------------------------------------------------------------------------------------------

def paint_uv_first(mesh):
    """The mesh's UV maps rebuilt as UVMap (new, empty) first, then the old first map as Source, then the others."""
    import numpy as np
    if mesh.uv_layers.get(PAINT_UV) is not None and mesh.uv_layers[0].name == PAINT_UV \
            and mesh.uv_layers.get(SOURCE_UV) is not None:
        return
    kept = []
    for n, layer in enumerate(mesh.uv_layers):
        data = np.empty(len(mesh.loops) * 2, dtype=np.float32)
        layer.data.foreach_get("uv", data)
        kept.append((SOURCE_UV if n == 0 else layer.name, data))
    while mesh.uv_layers:
        mesh.uv_layers.remove(mesh.uv_layers[0])
    mesh.uv_layers.new(name=PAINT_UV)
    for name, data in kept[:7]:
        mesh.uv_layers.new(name=name).data.foreach_set("uv", data)
    mesh.uv_layers.active = mesh.uv_layers[PAINT_UV]
    mesh.uv_layers[PAINT_UV].active_render = True


def _select_set_faces(obj, materials):
    """In object mode: only the faces wearing one of the materials selected, nothing hidden."""
    mesh = obj.data
    slots = {n for n, slot in enumerate(obj.material_slots) if slot.material in materials}
    picked = [p.material_index in slots for p in mesh.polygons]
    mesh.polygons.foreach_set("hide", [False] * len(mesh.polygons))
    mesh.polygons.foreach_set("select", picked)
    verts = [False] * len(mesh.vertices)
    edges = [False] * len(mesh.edges)
    for polygon, chosen in zip(mesh.polygons, picked):
        if chosen:
            for v in polygon.vertices:
                verts[v] = True
    mesh.vertices.foreach_set("hide", [False] * len(mesh.vertices))
    mesh.vertices.foreach_set("select", verts)
    mesh.edges.foreach_set("hide", [False] * len(mesh.edges))
    for edge in mesh.edges:
        edges[edge.index] = verts[edge.vertices[0]] and verts[edge.vertices[1]]
    mesh.edges.foreach_set("select", edges)


def unwrap_set(context, objects, materials, margin=MARGIN):
    """The set's faces, across its objects, unwrapped and packed into one 0..1 layout on UVMap."""
    for obj in objects:
        _select_set_faces(obj, materials)
    context.tool_settings.mesh_select_mode = (False, False, True)
    context.tool_settings.use_uv_select_sync = False
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        bpy.ops.uv.smart_project(angle_limit=math.radians(ANGLE_LIMIT_DEG), island_margin=0.0, area_weight=0.0,
                                 correct_aspect=True, scale_to_bounds=False)
        bpy.ops.uv.select_all(action="SELECT")
        bpy.ops.uv.average_islands_scale()
        _pack(margin)
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    # Overlaps left by the unwrap: coincident faces sharing their vertices (a surface modelled twice) land on the same
    # spot, the packer leaves the odd sliver, and a non-planar face can fold over itself. The later face is moved out
    # of the way, which makes it an island of its own; a folded face is triangulated first. Then the set is packed
    # again, until nothing overlaps.
    separated, shape = 0, "CONCAVE"
    for attempt in range(6):
        moved, folded = _stacked_faces(objects, materials)
        if not moved and not folded:
            return {"separated": separated, "packing": shape, "remaining": 0}
        for obj, polygons in moved.items():
            uv = obj.data.uv_layers[PAINT_UV].data
            for index in polygons:
                loops = list(obj.data.polygons[index].loop_indices)
                centre = sum((uv[loop].uv for loop in loops), uv[loops[0]].uv * 0) / len(loops)
                for loop in loops:  # shrunk about its centre: no longer joined to its neighbours, still in the tile
                    uv[loop].uv = centre + (uv[loop].uv - centre) * 0.9
            separated += len(polygons)
        for obj, polygons in folded.items():
            _triangulate(obj.data, polygons)
        if attempt >= 2:  # the concave packer keeps leaving slivers: islands packed by their bounding boxes
            shape = "AABB"
        for obj in objects:  # every face of the set packed, the ones triangulated just now included
            _select_set_faces(obj, materials)
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            bpy.ops.uv.select_all(action="SELECT")
            _pack(margin, shape)
        finally:
            bpy.ops.object.mode_set(mode="OBJECT")
    moved, folded = _stacked_faces(objects, materials)
    return {"separated": separated, "packing": shape, "remaining": sum(len(p) for p in moved.values()) +
            sum(len(p) for p in folded.values())}


def _pack(margin, shape="CONCAVE"):
    bpy.ops.uv.pack_islands(udim_source="CLOSEST_UDIM", rotate=True, scale=True, margin_method="FRACTION",
                            margin=margin, shape_method=shape)


def _triangulate(mesh, polygons):
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.faces.ensure_lookup_table()
    bmesh.ops.triangulate(bm, faces=[bm.faces[i] for i in polygons])
    bm.to_mesh(mesh)
    bm.free()


# Sampled at (i + 1) / 1024: every point the check samples ((k + 0.5) / 512) and as many between them
OVERLAP_GRID = 1024


def _stacked_faces(objects, materials, n=OVERLAP_GRID):
    """({object: {polygon}} of the set's faces whose UVs cover a spot an earlier face already covers,
    {object: {polygon}} of faces whose own triangles overlap: folded over themselves)."""
    import numpy as np
    grid = np.full((n, n), -1, dtype=np.int64)
    centres = (np.arange(n) + 1.0) / n
    polygon_of = []  # triangle id -> (object index, polygon index)
    moved, folded = {}, {}
    for number, obj in enumerate(objects):
        mesh = obj.data
        slots = {i for i, slot in enumerate(obj.material_slots) if slot.material in materials}
        uv = mesh.uv_layers[PAINT_UV].data
        mesh.calc_loop_triangles()
        for tri in mesh.loop_triangles:
            if tri.material_index not in slots:
                continue
            (x0, y0), (x1, y1), (x2, y2) = (uv[i].uv for i in tri.loops)
            area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
            if abs(area) < 1e-12:
                continue
            i0, i1 = max(math.ceil(min(x0, x1, x2) * n) - 1, 0), min(math.floor(max(x0, x1, x2) * n) - 1, n - 1)
            j0, j1 = max(math.ceil(min(y0, y1, y2) * n) - 1, 0), min(math.floor(max(y0, y1, y2) * n) - 1, n - 1)
            if i1 < i0 or j1 < j0:
                continue
            xs, ys = np.meshgrid(centres[i0:i1 + 1], centres[j0:j1 + 1], indexing="ij")
            sign = 1.0 if area > 0 else -1.0
            inside = ((((x1 - xs) * (y2 - ys) - (x2 - xs) * (y1 - ys)) * sign > 1e-12)
                      & (((x2 - xs) * (y0 - ys) - (x0 - xs) * (y2 - ys)) * sign > 1e-12)
                      & (((x0 - xs) * (y1 - ys) - (x1 - xs) * (y0 - ys)) * sign > 1e-12))
            if not inside.any():
                continue
            me = (number, tri.polygon_index)
            cells = grid[i0:i1 + 1, j0:j1 + 1]
            taken = np.unique(cells[inside])
            others = [polygon_of[t] for t in taken if t >= 0]
            if any(other != me for other in others):
                moved.setdefault(obj, set()).add(tri.polygon_index)
            elif others:
                folded.setdefault(obj, set()).add(tri.polygon_index)
            else:
                polygon_of.append(me)
                cells[inside & (cells < 0)] = len(polygon_of) - 1
    for obj, polygons in folded.items():
        polygons -= moved.get(obj, set())
    return moved, {obj: p for obj, p in folded.items() if p}


# Bake --------------------------------------------------------------------------------------------------------------

def _bake_target(material, image):
    node = material.node_tree.nodes.new("ShaderNodeTexImage")
    node.image = image
    node.name = node.label = "acpack.bake"
    material.node_tree.nodes.active = node
    return node


def bake_set(context, objects, materials, image, discard):
    """The materials' base colour, read through Source, baked onto UVMap into the image. Other materials on the
    same objects bake into the discard image."""
    scene = context.scene
    added = []
    for material in {slot.material for obj in objects for slot in obj.material_slots if slot.material}:
        material.use_nodes = True
        added.append((material, _bake_target(material, image if material in materials else discard)))
    # Cycles bakes object by object, so the set is baked as one joined copy, the only object rendered: the colour
    # pass needs no light from the others.
    selected = [obj for obj in context.view_layer.objects if obj.select_get()]
    active = context.view_layer.objects.active
    joined, meshes = _joined_copy(context, objects)
    others = [obj for obj in scene.objects if obj is not joined and not obj.hide_render]
    for obj in others:
        obj.hide_render = True
    engine, samples = scene.render.engine, None
    try:
        for obj in selected:
            obj.select_set(False)
        joined.select_set(True)
        context.view_layer.objects.active = joined
        uv = joined.data.uv_layers
        (uv.get(SOURCE_UV) or uv[PAINT_UV]).active_render = True
        scene.render.engine = "CYCLES"
        samples = scene.cycles.samples
        scene.cycles.samples = 1
        bpy.ops.object.bake(type="DIFFUSE", pass_filter={"COLOR"}, uv_layer=PAINT_UV, margin=16,
                            margin_type="EXTEND", use_clear=True, target="IMAGE_TEXTURES")
    finally:
        if samples is not None:
            scene.cycles.samples = samples
        scene.render.engine = engine
        bpy.data.objects.remove(joined)
        for mesh in meshes:
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)
        for obj in others:
            obj.hide_render = False
        for obj in selected:
            obj.select_set(True)
        context.view_layer.objects.active = active
        for material, node in added:
            material.node_tree.nodes.remove(node)


def _joined_copy(context, objects):
    """One object holding copies of the objects' meshes in their world places; (object, every mesh made)."""
    copies, meshes = [], []
    for obj in objects:
        copy = obj.copy()
        copy.data = obj.data.copy()
        meshes.append(copy.data)
        copy.parent = None
        copy.matrix_world = obj.matrix_world.copy()
        copy.hide_render = copy.hide_viewport = copy.hide_select = False
        context.scene.collection.objects.link(copy)
        copies.append(copy)
    joined = copies[0]
    if len(copies) > 1:
        with context.temp_override(active_object=joined, object=joined, selected_objects=copies,
                                   selected_editable_objects=copies):
            bpy.ops.object.join()
    return joined, meshes


def _source_license(objects, materials):
    ids = [obj.get("src.license") for obj in objects]
    for material in materials:
        ids += [node.image.get("src.license") for node in material.node_tree.nodes
                if node.type == "TEX_IMAGE" and node.image is not None]
    ids = [i for i in ids if i]
    return licenses.combine(ids) if any(licenses.is_gpl(i) for i in ids) else None


def set_material(name, image, sources):
    """The set's material: Principled BSDF, base colour from the baked image, or without one the sources' mean
    colour; transparent when all its sources are (alpha their mean), backface culling when all its sources cull."""
    material = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    material.use_nodes = True
    tree = material.node_tree
    bsdf = next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None) or \
        tree.nodes.new("ShaderNodeBsdfPrincipled")
    for node in [n for n in tree.nodes if n.type == "TEX_IMAGE"]:
        tree.nodes.remove(node)
    if image is not None:
        texture = tree.nodes.new("ShaderNodeTexImage")
        texture.image = image
        texture.location = (-400, 200)
        tree.links.new(texture.outputs["Color"], bsdf.inputs["Base Color"])
    else:
        colours = [_colour(m) for m in sources]
        bsdf.inputs["Base Color"].default_value = [sum(c[i] for c in colours) / len(colours) for i in range(3)] + [1.0]
    alphas = [_alpha(m) for m in sources]
    transparent = all(a < 0.999 for a in alphas)
    bsdf.inputs["Alpha"].default_value = sum(alphas) / len(alphas) if transparent else 1.0
    material.surface_render_method = "BLENDED" if transparent else "DITHERED"
    material.use_backface_culling = all(m.use_backface_culling for m in sources)
    return material, transparent or all(a >= 0.999 for a in alphas)


def _colour(material):
    bsdf = next((n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None) \
        if material.use_nodes else None
    return list(bsdf.inputs["Base Color"].default_value)[:3] if bsdf is not None else [0.8, 0.8, 0.8]


def _alpha(material):
    bsdf = next((n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None) \
        if material.use_nodes else None
    return bsdf.inputs["Alpha"].default_value if bsdf is not None else 1.0


def merge(obj, sets: dict, set_materials: dict):
    """The object's materials replaced by their sets' materials, faces kept on theirs."""
    mesh = obj.data
    old = [slot.material for slot in obj.material_slots]
    order = []
    for material in old:
        name = set_of(material.name, sets) if material else None
        if name is not None and name not in order:
            order.append(name)
    indices = [0] * len(mesh.polygons)
    mesh.polygons.foreach_get("material_index", indices)
    remap = []
    for material in old:
        name = set_of(material.name, sets) if material else None
        remap.append(order.index(name) if name in order else 0)
    mesh.materials.clear()
    for name in order:
        mesh.materials.append(set_materials[name])
    mesh.polygons.foreach_set("material_index", [remap[i] if i < len(remap) else 0 for i in indices])


# The operator's work -------------------------------------------------------------------------------------------------

def _single_user(objects):
    for obj in objects:
        if obj.data.users > 1:
            obj.data = obj.data.copy()


def _move_unused_textures(scene, blend_dir: Path, keep: set) -> list:
    """Folders of textures/ that aren't liveries and that no exported mesh uses any more, moved to painter/source/;
    the images still pointing there (on Reference parts, or orphaned) follow them."""
    textures = blend_dir / "textures"
    if not textures.is_dir():
        return []
    used = set()
    exported = {obj for collection in layout.exported_collections(scene) for obj in collection.objects}
    for obj in exported:
        for slot in getattr(obj, "material_slots", []):
            if slot.material and slot.material.use_nodes:
                for node in slot.material.node_tree.nodes:
                    if node.type == "TEX_IMAGE" and node.image is not None and node.image.filepath:
                        used.add(Path(bpy.path.abspath(node.image.filepath, start=str(blend_dir))).resolve())
    moved = []
    for folder in sorted(p for p in textures.iterdir() if p.is_dir() and p.name not in keep):
        if any(path.is_relative_to(folder.resolve()) for path in used):
            continue
        target = blend_dir / painter.FOLDER / painter.SOURCE / folder.name
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(folder), str(target))
        for image in bpy.data.images:  # orphans still pointing there, so a re-bake finds them
            if image.filepath:
                path = Path(bpy.path.abspath(image.filepath, start=str(blend_dir))).resolve()
                if path.is_relative_to(folder.resolve()):
                    image.filepath = str(target / path.relative_to(folder.resolve()))
        moved.append(folder.name)
    return moved


def _set_pack_props(material, sd_px, basis):
    """The set's sd size and KTX2 mode on its material, or neither when the set doesn't give them."""
    for prop, value in ((painter.SD_SIZE_PROP, sd_px), (painter.BASIS_PROP, basis)):
        if value:
            material[prop] = value
        elif prop in material:
            del material[prop]


def unwrap(context, blend_dir: Path, size: int = 2048, bake: bool = True) -> dict:
    """Steps 1, 2 and 4 for every set not done yet; step 3 (the source look baked) when bake is set."""
    scene = context.scene
    sets, sizes, sd, basis = _parse_sets()
    work = plan(scene, sets)
    if work["unmatched"]:
        raise UnwrapError(f"{len(work['unmatched'])} materials match no set in {SETS_TEXT}: "
                          f"{', '.join(work['unmatched'][:8])}")
    if work["bare"]:
        raise UnwrapError(f"meshes without a material: {', '.join(work['bare'][:8])}")
    livery = painter.liveries(scene)[0]
    source_dir = blend_dir / painter.FOLDER / painter.SOURCE
    livery_dir = blend_dir / "textures" / livery
    if bake:
        source_dir.mkdir(parents=True, exist_ok=True)
        livery_dir.mkdir(parents=True, exist_ok=True)
    collections = [c for c in scene.collection.children if c.name in layout.EXPORTED]
    todo = {name: objects for name, objects in work["sets"].items() if objects and name not in work["done"]}
    every = sorted({obj for objects in todo.values() for obj in objects}, key=lambda o: o.name)
    _single_user(every)
    for obj in every:
        paint_uv_first(obj.data)

    from .export import exposed
    discard = bpy.data.images.new("acpack.discard", 16, 16)
    results, set_materials, mixed = {}, {}, []
    try:
        for name, objects in todo.items():
            materials = {slot.material for obj in objects for slot in obj.material_slots
                         if slot.material and set_of(slot.material.name, sets) == name}
            with exposed(context, collections, objects):
                started = time.perf_counter()
                separated = unwrap_set(context, objects, materials)
                unwrapped = time.perf_counter()
                image = None
                set_size = sizes.get(name, size)
                if bake:
                    image = bpy.data.images.get(f"{name}_BaseColor.png")
                    if image is None or (image.size[0], image.size[1]) != (set_size, set_size):
                        if image is not None:
                            bpy.data.images.remove(image)
                        image = bpy.data.images.new(f"{name}_BaseColor.png", set_size, set_size)
                    bake_set(context, objects, materials, image, discard)
                bake_done = time.perf_counter()
            if image is not None:
                baked = source_dir / f"{name}_BaseColor.png"
                image.filepath_raw = str(baked)
                image.file_format = "PNG"
                image.save()
                shutil.copyfile(baked, livery_dir / baked.name)
                image.filepath = str(livery_dir / baked.name)
                image.reload()
                tag = _source_license(objects, materials)
                if tag:
                    image["src.license"] = tag
            material, uniform = set_material(name, image, sorted(materials, key=lambda m: m.name))
            material[painter.SIZE_PROP] = set_size
            _set_pack_props(material, sd.get(name), basis.get(name))
            if not uniform:
                mixed.append(name)
            set_materials[name] = material
            results[name] = {"objects": len(objects), "materials": len(materials), "size": set_size,
                             "separatedFaces": separated["separated"], "overlapsLeft": separated["remaining"],
                             "packing": separated["packing"],
                             "seconds": {"unwrap": round(unwrapped - started, 1), "bake": round(bake_done - unwrapped, 1)}}
        for name in work["done"]:
            set_materials[name] = bpy.data.materials[name]
            _set_pack_props(set_materials[name], sd.get(name), basis.get(name))  # changes without a new unwrap
        for obj in every:
            merge(obj, sets, set_materials)
    finally:
        bpy.data.images.remove(discard)
    moved = _move_unused_textures(scene, blend_dir, set(painter.liveries(scene)))
    if bpy.data.filepath:
        try:
            bpy.ops.file.make_paths_relative()
        except RuntimeError:
            pass
    lods = [c.name for c in scene.collection.children if c.name.startswith("Exterior.LOD")]
    return {"sets": results, "skipped": work["done"], "livery": livery, "moved": moved, "mixedAlpha": mixed,
            "lods": lods}
