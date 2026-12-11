# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The Physics collection drawn as what it means (docs/blender-scene.md §4), for the gear legs: each leg's tyre at full
extension and at its static sag, its strut travel, its contact point; the ground through the static contact points,
with the attitude the aircraft sits at and its lowest part that isn't a wheel. Handles in the viewport set the active
leg's travel and tyre radius, each drag one undo step; the sidebar shows its fields typed; Add > Aircraft Pack >
Gear Leg makes one.

Drawn in the viewport only: nothing here is an object, exported or rendered.
"""

import math

import blf
import bpy
import gpu
import numpy as np
from bpy.props import EnumProperty, FloatProperty, IntProperty, StringProperty
from bpy.app.handlers import persistent
from bpy_extras.view3d_utils import location_3d_to_region_2d, region_2d_to_origin_3d, region_2d_to_vector_3d
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector

from . import layout, rig

FORWARD = Vector((0.0, -1.0, 0.0))  # the nose points towards -Y
PORT = Vector((1.0, 0.0, 0.0))
UP = Vector((0.0, 0.0, 1.0))
GEAR_DEFAULTS = {"tireRadiusM": 0.2, "travelM": 0.15, "staticSagM": 0.05, "dampingRatio": 0.5, "steer": 0,
                 "maxSteerDeg": 0.0, "brakeChannel": -1}
STEER_ITEMS = [("0", "Locked", "the wheel doesn't turn"), ("1", "Steered", "turned by the rudder pedals"),
               ("2", "Castor", "turns freely")]

TYRE = (1.0, 0.85, 0.2)
STRUT = (1.0, 0.55, 0.1)
SAG = (0.3, 0.85, 1.0)
GROUND = (0.25, 0.85, 0.35)
WARN = (1.0, 0.25, 0.2)

_handles = []
_cache = {"mesh_key": None, "meshes": [], "plane_key": None, "lowest": None}


# The legs and the ground ---------------------------------------------------------------------------------------------

def is_gear(obj) -> bool:
    return obj is not None and obj.type == "EMPTY" and obj.name.startswith("Gear.") and ".LOD" not in obj.name


def gear_legs(scene) -> list:
    physics = bpy.data.collections.get("Physics")
    if physics is None:
        return []
    return [o for o in physics.all_objects if is_gear(o) and o.visible_get()]


def _get(obj, field):
    value = obj.get("fm." + field)
    if field == "tireRadiusM" and value is None:
        return float(obj.empty_display_size)
    return value if value is not None else GEAR_DEFAULTS[field]


def leg_state(obj, down=None) -> dict:
    """A leg's points: the wheel centre at full extension (the object's origin), the strut axis (local Z), the
    forward axis (local X), and at the static sag the wheel centre and the tyre's contact point (towards `down`)."""
    m = obj.matrix_world
    centre = m.translation.copy()
    z = (m.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
    x = (m.to_3x3() @ Vector((1.0, 0.0, 0.0))).normalized()
    radius = float(_get(obj, "tireRadiusM"))
    travel = float(_get(obj, "travelM"))
    sag = float(_get(obj, "staticSagM"))
    static = centre + z * sag
    down = (down or -UP).normalized()
    return {"obj": obj, "centre": centre, "z": z, "x": x, "radius": radius, "travel": travel, "sag": sag,
            "static": static, "contact": static + down * radius}


def ground_plane(legs: list):
    """The plane through the legs' static contact points (fitted, for more than three), its normal up; refined once
    with the contact points taken along the plane's own normal. None with fewer than three legs."""
    if len(legs) < 3:
        return None
    normal = UP
    point = None
    for _ in range(2):
        contacts = np.array([tuple(leg_state(leg["obj"], -normal)["contact"]) for leg in legs])
        point = contacts.mean(axis=0)
        _, _, vt = np.linalg.svd(contacts - point)
        n = Vector(vt[-1]).normalized()
        normal = n if n.z > 0 else -n
    return Vector(point), normal


def attitude(normal: Vector) -> tuple:
    """Pitch (nose up positive) and roll (right wing down positive), in degrees, of the aircraft resting on a ground
    whose normal, in the scene frame, is `normal`."""
    pitch = math.degrees(-math.atan2(normal.y, normal.z))
    roll = math.degrees(math.atan2(normal.x, normal.z))
    return pitch, roll


def attitude_text(pitch: float, roll: float) -> str:
    p = "level" if abs(pitch) < 0.05 else f"{abs(pitch):.1f}° nose {'up' if pitch > 0 else 'down'}"
    r = "wings level" if abs(roll) < 0.05 else f"{abs(roll):.1f}° {'right' if roll > 0 else 'left'} wing down"
    return f"{p}, {r}"


def invalidate():
    """Forget the Exterior meshes' vertices and the lowest part, read again at the next draw."""
    _cache.update(mesh_key=None, meshes=[], plane_key=None, lowest=None)


@persistent
def _on_load(*_args):
    invalidate()


@persistent
def _on_depsgraph(scene, depsgraph):
    for update in depsgraph.updates:
        if update.is_updated_geometry and (isinstance(update.id, bpy.types.Mesh) or
                                           (isinstance(update.id, bpy.types.Object) and update.id.type == "MESH")):
            invalidate()
            return


def _exterior_meshes():
    exterior = bpy.data.collections.get("Exterior")
    if exterior is None:
        return []
    meshes = [o for o in exterior.all_objects if o.type == "MESH" and o.visible_get()]
    key = tuple((o.name, len(o.data.vertices), tuple(round(v, 4) for v in o.matrix_world.translation))
                for o in meshes)
    if key != _cache["mesh_key"]:
        out = []
        for o in meshes:
            co = np.empty(len(o.data.vertices) * 3, dtype=np.float64)
            o.data.vertices.foreach_get("co", co)
            m = np.array(o.matrix_world)
            out.append((o.name, co.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]))
        _cache.update(mesh_key=key, meshes=out, plane_key=None)
    return _cache["meshes"]


def lowest_part(plane, legs: list):
    """The Exterior mesh nearest the ground that isn't at a wheel (its lowest point further than 1.5 tyre radii
    from every contact point), as (name, height above the ground in metres); None when there is none."""
    point, normal = plane
    meshes = _exterior_meshes()
    key = (tuple(round(c, 5) for c in (*point, *normal)), _cache["mesh_key"])
    if key == _cache["plane_key"]:
        return _cache["lowest"]
    contacts = [(np.array(tuple(leg_state(leg["obj"], -normal)["contact"])), leg["radius"]) for leg in legs]
    n = np.array(tuple(normal))
    p = np.array(tuple(point))
    best = None
    for name, verts in meshes:
        if not len(verts):
            continue
        heights = (verts - p) @ n
        i = int(np.argmin(heights))
        low = verts[i]
        along = [np.linalg.norm((low - c) - ((low - c) @ n) * n) for c, _ in contacts]
        if any(d < 1.5 * r for d, (_, r) in zip(along, contacts)):
            continue
        if best is None or heights[i] < best[1]:
            best = (name, float(heights[i]))
    _cache.update(plane_key=key, lowest=best)
    return best


# Drawing -------------------------------------------------------------------------------------------------------------

def _circle(centre, u, v, radius, segments=32):
    pts = [centre + (u * math.cos(2 * math.pi * i / segments) + v * math.sin(2 * math.pi * i / segments)) * radius
           for i in range(segments)]
    return [c for i in range(segments) for c in (pts[i], pts[(i + 1) % segments])]


def _lines(coords, colour, width, alpha=1.0):
    if not coords:
        return
    shader = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    region = bpy.context.region
    shader.uniform_float("viewportSize", (region.width, region.height))
    shader.uniform_float("lineWidth", width)
    shader.uniform_float("color", (*colour, alpha))
    batch_for_shader(shader, "LINES", {"pos": [tuple(c) for c in coords]}).draw(shader)


def _tris(coords, indices, colour, alpha):
    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    shader.uniform_float("color", (*colour, alpha))
    batch_for_shader(shader, "TRIS", {"pos": [tuple(c) for c in coords]}, indices=indices).draw(shader)


def _ground_frame(normal):
    u = (FORWARD - normal * FORWARD.dot(normal)).normalized()
    return u, normal.cross(u)


def _draw_ground(plane):
    point, normal = plane
    u, v = _ground_frame(normal)
    meshes = _exterior_meshes()
    if meshes:
        allv = np.concatenate([m for _, m in meshes if len(m)])
        rel = allv - np.array(tuple(point))
        us, vs = rel @ np.array(tuple(u)), rel @ np.array(tuple(v))
        umin, umax, vmin, vmax = us.min() - 1.0, us.max() + 1.0, vs.min() - 1.0, vs.max() + 1.0
    else:
        umin, umax, vmin, vmax = -5.0, 5.0, -5.0, 5.0
    corners = [point + u * a + v * b for a, b in ((umin, vmin), (umax, vmin), (umax, vmax), (umin, vmax))]
    gpu.state.depth_test_set("LESS_EQUAL")
    _tris(corners, [(0, 1, 2), (0, 2, 3)], GROUND, 0.12)
    grid = []
    for a in np.arange(math.ceil(umin), umax, 1.0):
        grid += [point + u * a + v * vmin, point + u * a + v * vmax]
    for b in np.arange(math.ceil(vmin), vmax, 1.0):
        grid += [point + u * umin + v * b, point + u * umax + v * b]
    _lines(grid, GROUND, 1.0, 0.35)
    _lines([c for i in range(4) for c in (corners[i], corners[(i + 1) % 4])], GROUND, 2.0, 0.8)


def _draw_leg(leg, selected):
    w = 1.0 if not selected else 2.0
    side = leg["x"].cross(leg["z"]).normalized()  # the axle
    # the tyre at full extension (faint) and at the static sag (bright), in the wheel's plane
    _lines(_circle(leg["centre"], leg["x"], leg["z"], leg["radius"]), TYRE, 1.0 * w, 0.35)
    _lines(_circle(leg["static"], leg["x"], leg["z"], leg["radius"]), TYRE, 2.0 * w, 0.95)
    # the strut's travel, from full extension to full compression, with end ticks
    top = leg["centre"] + leg["z"] * leg["travel"]
    tick = leg["radius"] * 0.5
    _lines([leg["centre"], top, top - side * tick, top + side * tick,
            leg["centre"] - side * tick, leg["centre"] + side * tick], STRUT, 3.0 * w)
    # the static sag on the strut, and the contact point
    _lines([leg["static"] - side * tick * 1.4, leg["static"] + side * tick * 1.4], SAG, 2.5 * w)
    c, r = leg["contact"], leg["radius"] * 0.25
    _lines([c - leg["x"] * r, c + leg["x"] * r, c - side * r, c + side * r], GROUND, 2.0 * w)


def _draw_view():
    context = bpy.context
    settings = context.scene.acpack
    if not settings.show_gear and not settings.show_ground:
        return
    gears = gear_legs(context.scene)
    if not gears:
        return
    plane = ground_plane([leg_state(g) for g in gears])
    down = -plane[1] if plane else None
    legs = [leg_state(g, down) for g in gears]
    gpu.state.blend_set("ALPHA")
    if settings.show_ground and plane:
        _draw_ground(plane)
    gpu.state.depth_test_set("NONE")
    if settings.show_gear:
        for leg in legs:
            _draw_leg(leg, leg["obj"].select_get())
    gpu.state.blend_set("NONE")


def _text(x, y, text, colour, size=12):
    font = 0
    blf.size(font, size)
    blf.color(font, *colour, 1.0)
    blf.enable(font, blf.SHADOW)
    blf.shadow(font, 3, 0.0, 0.0, 0.0, 0.9)
    blf.position(font, x, y, 0)
    blf.draw(font, text)
    blf.disable(font, blf.SHADOW)


def _draw_pixel():
    context = bpy.context
    settings = context.scene.acpack
    if not settings.show_labels or not (settings.show_gear or settings.show_ground):
        return
    gears = gear_legs(context.scene)
    if not gears:
        return
    region, rv3d = context.region, context.region_data
    plane = ground_plane([leg_state(g) for g in gears])
    if settings.show_gear:
        for g in gears:
            leg = leg_state(g, -plane[1] if plane else None)
            at = location_3d_to_region_2d(region, rv3d, leg["centre"] + leg["z"] * leg["travel"])
            if at is None:
                continue
            _text(at.x + 10, at.y + 4, g.name[5:], TYRE, 13)
            _text(at.x + 10, at.y - 12, f"travel {leg['travel']:.3f} · sag {leg['sag']:.3f} · tyre r {leg['radius']:.3f} m",
                  (0.9, 0.9, 0.9), 11)
    if settings.show_ground:
        y = region.height - 70
        if plane is None:
            _text(20, y, "Ground: needs three gear legs", WARN, 13)
            return
        _text(20, y, "On the ground: " + attitude_text(*attitude(plane[1])), GROUND, 13)
        lowest = lowest_part(plane, [leg_state(g, -plane[1]) for g in gears])
        if lowest:
            name, h = lowest
            colour = WARN if h < 0.05 else (0.9, 0.9, 0.9)
            what = "below the ground" if h < 0 else "above the ground"
            _text(20, y - 18, f"Lowest part not at a wheel: {name}, {abs(h):.3f} m {what}", colour, 12)


def _redraw(_self=None, context=None):
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


# Handles -------------------------------------------------------------------------------------------------------------

HANDLE_SNAP_M = 0.005  # with Ctrl held
HANDLE_PRECISE = 0.1   # with Shift held


def _active_gear():
    obj = bpy.context.active_object
    return obj if is_gear(obj) else None


def set_field(obj, field, value, minimum=None):
    """A gear leg's float field, rounded to 0.1 mm and kept above `minimum`; the tyre radius is also the empty's
    display size."""
    value = round(float(value), 4)
    obj["fm." + field] = max(minimum, value) if minimum is not None else value
    if field == "tireRadiusM":
        obj.empty_display_size = obj["fm." + field]


def axis_param(ray_origin, ray_direction, point, axis):
    """Where along the line `point` + t * `axis` (axis of unit length) the view ray comes closest: t, or None when
    the ray runs along the line."""
    d = ray_direction.normalized()
    w = point - ray_origin
    b = axis.dot(d)
    denominator = 1.0 - b * b
    if denominator < 1e-6:
        return None
    return (b * d.dot(w) - axis.dot(w)) / denominator


def drag_value(initial, t0, t, minimum, precise=False, snap=False):
    """A dragged length: the start value moved by how far the mouse went along the axis (a tenth of it when
    precise), on a 5 mm step when snapping, never below `minimum`."""
    value = initial + (t - t0) * (HANDLE_PRECISE if precise else 1.0)
    if snap:
        value = round(value / HANDLE_SNAP_M) * HANDLE_SNAP_M
    return max(minimum, value)


class ACPACK_GT_gear_length(bpy.types.Gizmo):
    """An arrow at the end of a leg's length (the strut's travel, the tyre's radius), dragged along it. Released, the
    change is one undo step (Blender doesn't record gizmo drags); Esc or right-click puts the value back."""
    bl_idname = "ACPACK_GT_gear_length"
    __slots__ = ("field", "label", "minimum", "along", "origin", "axis", "initial", "t0")

    def setup(self):
        self.use_draw_modal = True

    def draw(self, context):
        self.draw_preset_arrow(self.matrix_world, axis="POS_Z")

    def draw_select(self, context, select_id):
        self.draw_preset_arrow(self.matrix_world, axis="POS_Z", select_id=select_id)

    def _t(self, context, event):
        coord = (event.mouse_region_x, event.mouse_region_y)
        origin = region_2d_to_origin_3d(context.region, context.region_data, coord)
        direction = region_2d_to_vector_3d(context.region, context.region_data, coord)
        return axis_param(origin, direction, self.origin, self.axis)

    def invoke(self, context, event):
        obj = _active_gear()
        if obj is None:
            return {"CANCELLED"}
        frame = obj.matrix_world.normalized()
        self.origin = frame.translation.copy()
        self.axis = (frame.to_3x3() @ self.along).normalized()
        self.initial = float(_get(obj, self.field))
        self.t0 = self._t(context, event)
        return {"RUNNING_MODAL"} if self.t0 is not None else {"CANCELLED"}

    def modal(self, context, event, tweak):
        obj = _active_gear()
        t = self._t(context, event)
        if obj is not None and t is not None:
            set_field(obj, self.field, drag_value(self.initial, self.t0, t, self.minimum,
                                                  "PRECISE" in tweak, "SNAP" in tweak))
            context.area.header_text_set(f"{obj.name[5:]} {self.label}: {_get(obj, self.field):.4f} m")
        return {"RUNNING_MODAL"}

    def exit(self, context, cancel):
        context.area.header_text_set(None)
        obj = _active_gear()
        if obj is None:
            return
        if cancel:
            set_field(obj, self.field, self.initial)
        elif abs(float(_get(obj, self.field)) - self.initial) > 1e-9:
            bpy.ops.ed.undo_push(message=f"Gear leg {self.label}")


class ACPACK_GGT_gear_leg(bpy.types.GizmoGroup):
    """Drag the active gear leg's travel (up its strut) and tyre radius (forward)"""
    bl_idname = "ACPACK_GGT_gear_leg"
    bl_label = "Gear Leg"
    bl_space_type = "VIEW_3D"
    bl_region_type = "WINDOW"
    bl_options = {"3D", "PERSISTENT"}

    @classmethod
    def poll(cls, context):
        return context.scene.acpack.show_gear and _active_gear() is not None

    def setup(self, context):
        self.travel = self._arrow(STRUT, "travelM", "travel", 0.0, Vector((0.0, 0.0, 1.0)))
        self.radius = self._arrow(TYRE, "tireRadiusM", "tyre radius", 0.01, Vector((1.0, 0.0, 0.0)))

    def _arrow(self, colour, field, label, minimum, along):
        gz = self.gizmos.new(ACPACK_GT_gear_length.bl_idname)
        gz.field, gz.label, gz.minimum, gz.along = field, label, minimum, along
        gz.color = colour
        gz.alpha = 0.7
        gz.color_highlight = tuple(min(1.0, c + 0.25) for c in colour)
        gz.alpha_highlight = 1.0
        gz.scale_basis = 0.15
        return gz

    def draw_prepare(self, context):
        obj = _active_gear()
        if obj is None:
            return
        frame = obj.matrix_world.normalized()
        # each arrow at the end of its length: the top of the travel up the strut, the tyre's front
        self.travel.matrix_basis = frame @ Matrix.Translation((0.0, 0.0, float(_get(obj, "travelM"))))
        self.radius.matrix_basis = (frame @ Matrix.Translation((float(_get(obj, "tireRadiusM")), 0.0, 0.0))
                                    @ Matrix.Rotation(math.radians(90.0), 4, "Y"))  # its Z turned onto local X


# Typed fields ---------------------------------------------------------------------------------------------------------

def _prop(field, cast=float, minimum=None):
    def get(self):
        return cast(_get(self, field)) if is_gear(self) else cast(0)

    def set_(self, value):
        if not is_gear(self):
            return
        if cast is float:
            set_field(self, field, value, minimum)
        else:
            self["fm." + field] = cast(value)
    return get, set_


def _steer_get(self):
    return int(_get(self, "steer")) if is_gear(self) else 0


def _steer_set(self, value):
    if is_gear(self):
        self["fm.steer"] = int(value)


OBJECT_PROPS = {
    "acpack_tire_radius": lambda: FloatProperty(name="Tyre radius", unit="LENGTH", precision=3, step=1,
                                                get=_prop("tireRadiusM", float, 0.01)[0],
                                                set=_prop("tireRadiusM", float, 0.01)[1]),
    "acpack_travel": lambda: FloatProperty(name="Travel", unit="LENGTH", precision=3, step=1,
                                           description="the strut's travel from full extension to full compression",
                                           get=_prop("travelM", float, 0.0)[0], set=_prop("travelM", float, 0.0)[1]),
    "acpack_static_sag": lambda: FloatProperty(name="Static sag", unit="LENGTH", precision=3, step=1,
                                               description="the strut's compression at rest under the aircraft's weight",
                                               get=_prop("staticSagM", float, 0.0)[0],
                                               set=_prop("staticSagM", float, 0.0)[1]),
    "acpack_damping": lambda: FloatProperty(name="Damping ratio", min=0.0, soft_max=2.0,
                                            get=_prop("dampingRatio", float, 0.0)[0],
                                            set=_prop("dampingRatio", float, 0.0)[1]),
    "acpack_steer": lambda: EnumProperty(name="Steering", items=STEER_ITEMS, get=_steer_get, set=_steer_set),
    "acpack_max_steer": lambda: FloatProperty(name="Max steer", subtype="NONE", precision=1, min=0.0, max=90.0,
                                              get=_prop("maxSteerDeg", float, 0.0)[0],
                                              set=_prop("maxSteerDeg", float, 0.0)[1]),
    "acpack_brake": lambda: IntProperty(name="Brake channel", min=-1, max=7,
                                        description="the brake channel this wheel answers, -1 for none",
                                        get=_prop("brakeChannel", int)[0], set=_prop("brakeChannel", int)[1]),
}


class ACPACK_PT_physics_display(bpy.types.Panel):
    bl_label = "Physics"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Aircraft"

    def draw(self, context):
        settings = context.scene.acpack
        row = self.layout.row(align=True)
        row.prop(settings, "show_gear", toggle=True)
        row.prop(settings, "show_ground", toggle=True)
        row.prop(settings, "show_labels", toggle=True)
        obj = context.active_object
        if is_gear(obj):
            box = self.layout.box()
            box.label(text=obj.name, icon="MESH_UVSPHERE")
            col = box.column(align=True)
            for name in ("acpack_tire_radius", "acpack_travel", "acpack_static_sag", "acpack_damping"):
                col.prop(obj, name)
            col = box.column(align=True)
            col.prop(obj, "acpack_steer")
            if obj.acpack_steer != "0":
                col.prop(obj, "acpack_max_steer")
            col.prop(obj, "acpack_brake")
        gears = gear_legs(context.scene)
        plane = ground_plane([leg_state(g) for g in gears])
        if plane:
            col = self.layout.column(align=True)
            col.label(text="On the ground: " + attitude_text(*attitude(plane[1])))
            lowest = lowest_part(plane, [leg_state(g, -plane[1]) for g in gears])
            if lowest:
                col.label(text=f"Lowest other part: {lowest[0]}, {lowest[1]:.3f} m",
                          icon="ERROR" if lowest[1] < 0.05 else "NONE")


# Add > Aircraft Pack -------------------------------------------------------------------------------------------------

class ACPACK_OT_add_gear_leg(bpy.types.Operator):
    """Add a gear leg to Physics at the 3D cursor: its origin the fully extended wheel centre, Z up the strut"""
    bl_idname = "acpack.add_gear_leg"
    bl_label = "Gear Leg"
    bl_options = {"REGISTER", "UNDO"}

    leg: EnumProperty(name="Leg", items=[(n, n, "") for n in rig.LEGS] + [("Other", "Other", "")], default="MainL")
    other: StringProperty(name="Name", default="Aux")

    def execute(self, context):
        name = "Gear." + (self.other if self.leg == "Other" else self.leg)
        if name in bpy.data.objects:
            self.report({"ERROR"}, f"{name} exists already")
            return {"CANCELLED"}
        physics = layout.ensure_collections(context.scene)["Physics"]
        obj = bpy.data.objects.new(name, None)
        obj.empty_display_type = "SPHERE"
        obj.matrix_world = layout.frame(FORWARD, UP, context.scene.cursor.location)
        for field, value in GEAR_DEFAULTS.items():
            obj["fm." + field] = value
        obj.empty_display_size = GEAR_DEFAULTS["tireRadiusM"]
        physics.objects.link(obj)
        for o in context.selected_objects:
            o.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        return {"FINISHED"}


class ACPACK_MT_add(bpy.types.Menu):
    bl_idname = "ACPACK_MT_add"
    bl_label = "Aircraft Pack"

    def draw(self, context):
        self.layout.operator_menu_enum(ACPACK_OT_add_gear_leg.bl_idname, "leg", text="Gear Leg", icon="MESH_UVSPHERE")


def _add_menu(self, context):
    self.layout.menu(ACPACK_MT_add.bl_idname, icon="OUTLINER_OB_EMPTY")


CLASSES = (ACPACK_GT_gear_length, ACPACK_GGT_gear_leg, ACPACK_PT_physics_display, ACPACK_OT_add_gear_leg,
           ACPACK_MT_add)


def register():
    for name, make in OBJECT_PROPS.items():
        setattr(bpy.types.Object, name, make())
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.VIEW3D_MT_add.append(_add_menu)
    _handles.append(bpy.types.SpaceView3D.draw_handler_add(_draw_view, (), "WINDOW", "POST_VIEW"))
    _handles.append(bpy.types.SpaceView3D.draw_handler_add(_draw_pixel, (), "WINDOW", "POST_PIXEL"))
    bpy.app.handlers.load_post.append(_on_load)
    bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph)


def unregister():
    for handlers, function in ((bpy.app.handlers.load_post, _on_load),
                               (bpy.app.handlers.depsgraph_update_post, _on_depsgraph)):
        if function in handlers:
            handlers.remove(function)
    invalidate()
    while _handles:
        bpy.types.SpaceView3D.draw_handler_remove(_handles.pop(), "WINDOW")
    bpy.types.VIEW3D_MT_add.remove(_add_menu)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    for name in OBJECT_PROPS:
        delattr(bpy.types.Object, name)
