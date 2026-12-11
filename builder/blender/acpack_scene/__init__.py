# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Aircraft Pack Scene: prepare, normalize, rig, validate and export a prepared-aircraft scene, and take it to
Substance Painter and back (docs/blender-scene.md).

The tools are in the 3D viewport's sidebar, tab Aircraft.
"""

import json
from pathlib import Path

import bmesh
import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, PointerProperty,
                       StringProperty)
from . import checks, export, iclone, layout, lods, normalize, overlays, painter, rig, unwrap

REPORT_TEXT = "acpack-validation.txt"
_suspend_preview = False


def _channel_search(_self, _context, edit_text):
    return [c for c in sorted(rig.CHANNELS) if edit_text.lower() in c.lower()] + ["cosmetic."]


def _preview_changed(_item, context):
    if not _suspend_preview:
        rig.apply_preview(context.scene, {i.channel: i.value for i in context.scene.acpack.channels})


class AcpackChannel(bpy.types.PropertyGroup):
    channel: StringProperty()
    value: FloatProperty(name="Value", update=_preview_changed, soft_min=-1.0, soft_max=1.0)


class AcpackSettings(bpy.types.PropertyGroup):
    channels: CollectionProperty(type=AcpackChannel)
    validation: StringProperty(name="Last validation", default="")
    show_gear: BoolProperty(name="Gear", default=True, update=overlays._redraw,
                            description="Draw the gear legs: tyres, strut travel, static sag, contact points")
    show_ground: BoolProperty(name="Ground", default=True, update=overlays._redraw,
                              description="Draw the ground through the static contact points, with the attitude")
    show_labels: BoolProperty(name="Labels", default=True, update=overlays._redraw,
                              description="Labels of the selected Physics objects: name, sizes, fields")
    show_mass: BoolProperty(name="Mass", default=True, update=overlays._redraw,
                            description="Draw the centre of mass")
    show_surfaces: BoolProperty(name="Surfaces", default=True, update=overlays._redraw,
                                description="Draw the surfaces' panels with their force stations")
    show_forces: BoolProperty(name="Forces", default=True, update=overlays._redraw,
                              description="Draw the force stations' arrows, coloured by role")
    show_strikes: BoolProperty(name="Strikes", default=True, update=overlays._redraw,
                               description="Draw the strike shapes")
    show_lights: BoolProperty(name="Lights", default=True, update=overlays._redraw,
                              description="Draw the lights: a marker's glow, a spot's cone")
    show_propeller: BoolProperty(name="Propeller", default=True, update=overlays._redraw,
                                 description="Draw the propeller disc")
    show_eye: BoolProperty(name="Eye", default=True, update=overlays._redraw,
                           description="Draw the eye point's view")
    show_points: BoolProperty(name="Points", default=True, update=overlays._redraw,
                              description="Draw the key points, and a grip's or foot's line to its seat")
    show_plates: BoolProperty(name="Plates", default=True, update=overlays._redraw,
                              description="Draw the widget plates with their widget, and a selected plate's hidden "
                                          "parts")
    show_sounds: BoolProperty(name="Sounds", default=True, update=overlays._redraw,
                              description="Draw the sounds, and a selected sound's falloff")


KIND_ITEMS = [(k, k.capitalize(), f"{k} about or along the joint's local X") for k in rig.KINDS]
AXIS_ITEMS = [(a, a, f"the model's {a} axis") for a in normalize.AXES]


class ACPACK_OT_prepare_scene(bpy.types.Operator):
    """Metric units, the Exterior, Cockpit, Physics and Reference collections, loose objects moved to Exterior,
    and the Physics objects that are missing, to be placed on the aircraft"""
    bl_idname = "acpack.prepare_scene"
    bl_label = "Prepare Scene"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        created = layout.prepare_scene(context.scene)
        self.report({"INFO"}, f"Scene prepared; {len(created)} Physics objects added")
        return {"FINISHED"}


class ACPACK_OT_normalize(bpy.types.Operator):
    """Turn the selected objects and their children to the scene frame (nose -Y, up +Z), scale them, put the 3D
    cursor's point at the origin, and apply the transforms on their meshes"""
    bl_idname = "acpack.normalize"
    bl_label = "Normalize Imported"
    bl_options = {"REGISTER", "UNDO"}

    nose: EnumProperty(name="Nose along", items=AXIS_ITEMS, default="-Y")
    up: EnumProperty(name="Up along", items=AXIS_ITEMS, default="+Z")
    scale: FloatProperty(name="Scale", default=1.0, min=1e-6, soft_max=100.0)
    length_m: FloatProperty(name="Fit length", description="The aircraft's length in metres; 0 uses Scale",
                            default=0.0, min=0.0, unit="LENGTH")
    cursor_origin: BoolProperty(name="Cursor is the reference point", default=False)

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT" and context.selected_objects

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        origin = context.scene.cursor.location.copy() if self.cursor_origin else None
        try:
            result = normalize.normalize(context, list(context.selected_objects), self.nose, self.up, self.scale,
                                         self.length_m, origin)
        except normalize.NormalizeError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, f"{result['meshes']} meshes normalized, scale {result['scale']:.6g}")
        return {"FINISHED"}


class ACPACK_OT_pick_hinge(bpy.types.Operator):
    """Put the 3D cursor on the hinge line through the two selected vertices, its X along the line: Make Joint
    then uses it as the pivot and axis"""
    bl_idname = "acpack.pick_hinge"
    bl_label = "Pick Hinge"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.mode == "EDIT_MESH"

    def execute(self, context):
        obj = context.edit_object
        mesh = bmesh.from_edit_mesh(obj.data)
        selected = [v for v in mesh.verts if v.select]
        if len(selected) != 2:
            self.report({"ERROR"}, f"select exactly two vertices on the hinge line ({len(selected)} selected)")
            return {"CANCELLED"}
        history = [e for e in mesh.select_history if isinstance(e, bmesh.types.BMVert)]
        if len(history) == 2:
            selected = history  # the first one picked is the line's start
        p1, p2 = (obj.matrix_world @ v.co for v in selected)
        if (p2 - p1).length < 1e-6:
            self.report({"ERROR"}, "the two vertices are at the same place")
            return {"CANCELLED"}
        context.scene.cursor.matrix = layout.frame(p2 - p1, layout.UP, (p1 + p2) / 2)
        self.report({"INFO"}, "Cursor on the hinge; its X is the axis")
        return {"FINISHED"}


class ACPACK_OT_make_joint(bpy.types.Operator):
    """A joint at the 3D cursor (its X is the axis) between the selected parts and their parent"""
    bl_idname = "acpack.make_joint"
    bl_label = "Make Joint"
    bl_options = {"REGISTER", "UNDO"}

    kind: EnumProperty(name="Kind", items=KIND_ITEMS, default="rotate")
    channel: StringProperty(name="Channel", default="surface.elevator", search=_channel_search)
    name: StringProperty(name="Name", description="Empty: the active part's name and the kind")

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT" and context.selected_objects

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        parts = list(context.selected_objects)
        joint = rig.make_joint(context, parts, self.kind, self.channel.strip(), self.name.strip(),
                               context.scene.cursor.matrix.copy())
        for obj in context.selected_objects:
            obj.select_set(False)
        joint.select_set(True)
        context.view_layer.objects.active = joint
        _refresh_channels(context.scene)
        self.report({"INFO"}, f"{joint.name}: {self.kind} on {self.channel}")
        return {"FINISHED"}


class ACPACK_OT_set_map(bpy.types.Operator):
    """Set the active joint's map from its input range and the outputs at its ends"""
    bl_idname = "acpack.set_map"
    bl_label = "Set Map"
    bl_options = {"REGISTER", "UNDO"}

    in_low: FloatProperty(name="Input low")
    in_high: FloatProperty(name="Input high", default=1.0)
    out_low: FloatProperty(name="Output at low", description="Degrees, metres, or degrees per second")
    out_high: FloatProperty(name="Output at high", default=20.0)
    through_zero: BoolProperty(name="Neutral at 0", description="Output 0 at input 0 when the range spans it",
                               default=True)

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and rig.is_joint(context.active_object)

    def invoke(self, context, event):
        joint = context.active_object
        points = rig.pairs(joint.get("rig.map", []))
        if len(points) >= 2:
            (self.in_low, self.out_low), (self.in_high, self.out_high) = points[0], points[-1]
        else:
            self.in_low, self.in_high = rig.channel_range(joint.get("rig.channel", ""))
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        if self.in_high <= self.in_low:
            self.report({"ERROR"}, "Input high must be above Input low")
            return {"CANCELLED"}
        flat = [self.in_low, self.out_low]
        if self.through_zero and self.in_low < 0.0 < self.in_high:
            flat += [0.0, 0.0]
        flat += [self.in_high, self.out_high]
        context.active_object["rig.map"] = flat
        _preview_changed(None, context)
        return {"FINISHED"}


class ACPACK_OT_flip_sign(bpy.types.Operator):
    """Negate the active joint's map outputs: the part moves the other way for the same input"""
    bl_idname = "acpack.flip_sign"
    bl_label = "Flip Sign"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and rig.is_joint(context.active_object)

    def execute(self, context):
        joint = context.active_object
        flat = list(joint.get("rig.map", []))
        joint["rig.map"] = [v if i % 2 == 0 else -v for i, v in enumerate(flat)]
        _preview_changed(None, context)
        return {"FINISHED"}


def _refresh_channels(scene):
    global _suspend_preview
    current = {i.channel: i.value for i in scene.acpack.channels}
    _suspend_preview = True
    try:
        scene.acpack.channels.clear()
        for channel in rig.scene_channels(scene):
            item = scene.acpack.channels.add()
            item.channel = channel
            item.value = current.get(channel, 0.0)
    finally:
        _suspend_preview = False


class ACPACK_OT_preview_refresh(bpy.types.Operator):
    """List a preview slider for every channel the scene's joints use"""
    bl_idname = "acpack.preview_refresh"
    bl_label = "Refresh Channels"

    def execute(self, context):
        _refresh_channels(context.scene)
        return {"FINISHED"}


class ACPACK_OT_preview_reset(bpy.types.Operator):
    """Put every posed joint back at rest and the sliders at 0"""
    bl_idname = "acpack.preview_reset"
    bl_label = "Reset Preview"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        global _suspend_preview
        count = rig.reset_preview(context.scene)
        _suspend_preview = True
        try:
            for item in context.scene.acpack.channels:
                item.value = 0.0
        finally:
            _suspend_preview = False
        self.report({"INFO"}, f"{count} joints back at rest")
        return {"FINISHED"}


class ACPACK_OT_validate(bpy.types.Operator):
    """Run the exporter's checks (blender-scene.md §6); the findings go to the text block acpack-validation.txt"""
    bl_idname = "acpack.validate"
    bl_label = "Validate"

    def execute(self, context):
        blend_dir = Path(bpy.data.filepath).parent if bpy.data.filepath else None
        findings = checks.run(context.scene, blend_dir)
        text = bpy.data.texts.get(REPORT_TEXT) or bpy.data.texts.new(REPORT_TEXT)
        text.clear()
        text.write(checks.report_text(findings))
        context.scene.acpack.validation = checks.summary(findings)
        if not bpy.data.filepath:
            self.report({"WARNING"}, "Save the .blend first: images and sounds are checked beside it")
        errors = any(f["level"] == "error" for f in findings)
        # The check ran: findings are a warning, not an operator failure.
        self.report({"WARNING" if errors else "INFO"}, f"Validation: {checks.summary(findings)} (see {REPORT_TEXT})")
        return {"FINISHED"}


class ACPACK_OT_export(bpy.types.Operator):
    """Validate, then write the pack's content (GLBs, textures, sounds, pack-data.json) to a folder, for
    `python -m acpack pack`"""
    bl_idname = "acpack.export"
    bl_label = "Export Pack Content"

    directory: StringProperty(name="Folder", subtype="DIR_PATH",
                              description="An empty folder, or an earlier export, which is replaced")

    def invoke(self, context, _event):
        if not bpy.data.filepath:
            self.report({"ERROR"}, "Save the .blend first: textures and sounds are read beside it")
            return {"CANCELLED"}
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        if not bpy.data.filepath or not self.directory:
            self.report({"ERROR"}, "Save the .blend and choose a folder")
            return {"CANCELLED"}
        try:
            data = export.export_content(context, Path(bpy.path.abspath(self.directory)))
        except export.ExportError as error:
            if error.findings:
                text = bpy.data.texts.get(REPORT_TEXT) or bpy.data.texts.new(REPORT_TEXT)
                text.clear()
                text.write(checks.report_text(error.findings))
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Exported {data['pack']}: {len(data['glb'])} GLBs, {len(data['rig'])} joints,"
                              f" liveries {', '.join(data['liveries']) or 'none'}")
        return {"FINISHED"}


class ACPACK_OT_export_iclone(bpy.types.Operator):
    """Write iclone/<id>-iclone.fbx beside the .blend: Exterior and Cockpit with a marker at each seat, grip and
    foot key point, to pose a character on them in iClone"""
    bl_idname = "acpack.export_iclone"
    bl_label = "Export for iClone"

    def execute(self, context):
        if not bpy.data.filepath:
            self.report({"ERROR"}, "Save the .blend first: the iclone folder is beside it")
            return {"CANCELLED"}
        try:
            result = iclone.export_for_iclone(context, Path(bpy.data.filepath).parent)
        except iclone.ICloneError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, f"{result['file']}: {result['meshes']} meshes, markers "
                              f"{', '.join(result['markers']) or 'none (no Seat, Grip or Foot point)'}")
        return {"FINISHED"}


class ACPACK_OT_make_lods(bpy.types.Operator):
    """Exterior copied into Exterior.LOD1, Exterior.LOD2... with fewer triangles, joints, parts and part groups
    as in Exterior; the earlier LOD collections are replaced"""
    bl_idname = "acpack.make_lods"
    bl_label = "Make LODs"
    bl_options = {"REGISTER", "UNDO"}

    ratios: StringProperty(name="Ratios", default="",
                           description="Each level's share of Exterior's triangles, such as 0.5 0.25; empty: the"
                                       " scene's pack.lodRatios, else 0.5 0.25")

    def execute(self, context):
        try:
            if self.ratios.strip():
                context.scene[lods.RATIOS_PROP] = self.ratios.strip()
            values = lods.ratios(context.scene)
            result = lods.make_lods(context, values)
        except lods.LodError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        levels = ", ".join(f"{r['collection']} {r['triangles']} triangles ({r['ratio']:g})" for r in result)
        self.report({"INFO"}, f"Made from {result[0]['trianglesBefore']} triangles: {levels}")
        return {"FINISHED"}


class ACPACK_OT_unwrap_for_painter(bpy.types.Operator):
    """Group the materials into the texture sets of painter.sets.json, give each set one non-overlapping UV layout
    (the old UVs kept as the map Source), bake the source look onto it and merge each set's materials into one"""
    bl_idname = "acpack.unwrap_for_painter"
    bl_label = "Unwrap for Painter"
    bl_options = {"REGISTER", "UNDO"}

    size: EnumProperty(name="Bake size", items=[(s, s, f"{s} px") for s in ("1024", "2048", "4096")],
                       default="2048")
    bake: BoolProperty(name="Bake the source look", default=True,
                       description="The source materials' colours and images baked onto the new UVs, one image per"
                                   " set (painter/source/<Set>_BaseColor.png), as a reference or a base to paint on")

    def execute(self, context):
        if not bpy.data.filepath:
            self.report({"ERROR"}, "Save the .blend first: the baked textures are written beside it")
            return {"CANCELLED"}
        if unwrap.SETS_TEXT not in bpy.data.texts:
            text = bpy.data.texts.new(unwrap.SETS_TEXT)
            text.write(json.dumps(unwrap.suggest_sets(context.scene), indent=2) + "\n")
            self.report({"WARNING"}, f"Wrote {unwrap.SETS_TEXT}, one set per material prefix: merge them into a"
                                     " few texture sets, then run Unwrap for Painter again")
            return {"CANCELLED"}
        try:
            result = unwrap.unwrap(context, Path(bpy.data.filepath).parent, int(self.size), self.bake)
        except unwrap.UnwrapError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        if result["mixedAlpha"]:
            self.report({"WARNING"}, f"sets mixing transparent and opaque materials (made opaque):"
                                     f" {', '.join(result['mixedAlpha'])}")
        if result["lods"]:
            self.report({"WARNING"}, f"{', '.join(result['lods'])} keep their materials: make LODs after the unwrap")
        if result["moved"]:
            self.report({"INFO"}, f"textures/ folders no longer used, moved to painter/source/:"
                                  f" {', '.join(result['moved'])}")
        done = ", ".join(f"{name} ({r['materials']} materials)" for name, r in result["sets"].items())
        self.report({"INFO"}, f"Unwrapped and baked: {done or 'nothing left to do'}")
        return {"FINISHED"}


class ACPACK_OT_send_to_painter(bpy.types.Operator):
    """Write painter/<id>_low.fbx (Exterior and Cockpit, triangulated, every material a texture set), the Bake.High
    meshes as <id>_high.fbx, the export preset and <id>.painter.json beside the .blend"""
    bl_idname = "acpack.send_to_painter"
    bl_label = "Send to Painter"

    def execute(self, context):
        if not bpy.data.filepath:
            self.report({"ERROR"}, "Save the .blend first: the painter folder is beside it")
            return {"CANCELLED"}
        try:
            result = painter.send(context, Path(bpy.data.filepath).parent)
        except painter.PainterError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        for warning in result["warnings"][:10]:
            self.report({"WARNING"}, warning)
        self.report({"INFO"}, f"{result['mesh']}: {result['meshes']} meshes, {len(result['textureSets'])} texture"
                              f" sets{', with ' + result['high'] if result['high'] else ''}")
        return {"FINISHED"}


class ACPACK_OT_load_painter_textures(bpy.types.Operator):
    """Wire every material to its Painter textures in textures/<livery>/: <Material>_BaseColor, _Normal and _ORM"""
    bl_idname = "acpack.load_painter_textures"
    bl_label = "Load Painter Textures"
    bl_options = {"REGISTER", "UNDO"}

    livery: StringProperty(name="Livery", description="Empty: the first of the scene's painter.liveries")

    def execute(self, context):
        if not bpy.data.filepath:
            self.report({"ERROR"}, "Save the .blend first: the textures are beside it")
            return {"CANCELLED"}
        try:
            result = painter.load_textures(context.scene, Path(bpy.data.filepath).parent, self.livery.strip())
        except painter.PainterError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        for line in result["partial"][:10]:
            self.report({"WARNING"}, line)
        if result["missing"]:
            self.report({"WARNING"}, f"{len(result['missing'])} materials have no {result['livery']} BaseColor:"
                                     f" {', '.join(result['missing'][:5])}")
        if result["staleLiveries"]:
            self.report({"WARNING"}, f"textures/ folders not among the liveries (the export would ship them):"
                                     f" {', '.join(result['staleLiveries'])}")
        self.report({"INFO"}, f"{len(result['wired'])} materials wired to textures/{result['livery']}/")
        return {"FINISHED"}


class ACPACK_PT_panel(bpy.types.Panel):
    bl_label = "Aircraft Pack"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Aircraft"

    def draw(self, context):
        settings = context.scene.acpack
        scene = context.scene
        col = self.layout.column(align=True)
        col.label(text="Scene")
        col.operator(ACPACK_OT_prepare_scene.bl_idname, icon="OUTLINER_COLLECTION")
        col.operator(ACPACK_OT_normalize.bl_idname, icon="ORIENTATION_GLOBAL")
        if "pack.id" in scene and "pack.license" in scene:
            col.prop(scene, '["pack.id"]', text="Pack id")
            col.prop(scene, '["pack.license"]', text="Pack license")

        col = self.layout.column(align=True)
        col.label(text="Rig")
        col.operator(ACPACK_OT_pick_hinge.bl_idname, icon="PIVOT_CURSOR")
        col.operator(ACPACK_OT_make_joint.bl_idname, icon="EMPTY_ARROWS")
        joint = context.active_object
        if joint is not None and rig.is_joint(joint):
            box = self.layout.box()
            box.label(text=joint.name, icon="EMPTY_ARROWS")
            box.prop(joint, '["rig.kind"]', text="Kind")
            box.prop(joint, '["rig.channel"]', text="Channel")
            box.label(text="Map: " + ", ".join(f"{x:g} → {y:g}" for x, y in rig.pairs(joint.get("rig.map", []))))
            row = box.row(align=True)
            row.operator(ACPACK_OT_set_map.bl_idname)
            row.operator(ACPACK_OT_flip_sign.bl_idname)

        col = self.layout.column(align=True)
        row = col.row(align=True)
        row.label(text="Preview")
        row.operator(ACPACK_OT_preview_refresh.bl_idname, text="", icon="FILE_REFRESH")
        row.operator(ACPACK_OT_preview_reset.bl_idname, text="", icon="LOOP_BACK")
        for item in settings.channels:
            col.prop(item, "value", text=item.channel)

        col = self.layout.column(align=True)
        col.label(text="Validate")
        col.operator(ACPACK_OT_validate.bl_idname, icon="CHECKMARK")
        if settings.validation:
            col.label(text=settings.validation)
        col.operator(ACPACK_OT_export.bl_idname, icon="EXPORT")
        col.operator(ACPACK_OT_export_iclone.bl_idname, icon="ARMATURE_DATA")

        col = self.layout.column(align=True)
        col.label(text="Painter")
        col.operator(ACPACK_OT_unwrap_for_painter.bl_idname, icon="UV")
        col.operator(ACPACK_OT_send_to_painter.bl_idname, icon="BRUSH_DATA")
        col.operator(ACPACK_OT_load_painter_textures.bl_idname, icon="TEXTURE")
        col.operator(ACPACK_OT_make_lods.bl_idname, icon="MOD_DECIM")


CLASSES = (AcpackChannel, AcpackSettings, ACPACK_OT_prepare_scene, ACPACK_OT_normalize, ACPACK_OT_pick_hinge,
           ACPACK_OT_make_joint, ACPACK_OT_set_map, ACPACK_OT_flip_sign, ACPACK_OT_preview_refresh,
           ACPACK_OT_preview_reset, ACPACK_OT_validate, ACPACK_OT_export, ACPACK_OT_export_iclone,
           ACPACK_OT_unwrap_for_painter,
           ACPACK_OT_send_to_painter, ACPACK_OT_load_painter_textures, ACPACK_OT_make_lods, ACPACK_PT_panel)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.acpack = PointerProperty(type=AcpackSettings)
    overlays.register()


def unregister():
    overlays.unregister()
    del bpy.types.Scene.acpack
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
