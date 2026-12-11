# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The Physics collection drawn as what it means (docs/blender-scene.md §4), in the 3D viewport only: nothing here is
an object, exported or rendered. Each kind of physics.py has its drawing and a toggle: the gear legs (the tyre at full
extension and at its static sag, the strut travel, the contact point) and the ground through the static contact
points, with the attitude the aircraft rests at and its lowest part that isn't a wheel; the centre of mass; the
surfaces' panels with their force stations; the forces; the strike shapes; the lights; the propeller disc; the eye
point's view; the sounds' falloff. Handles drag the active object's lengths, each drag one undo step; the Physics
panel shows its fields typed.
"""

import math

import blf
import bpy
import gpu
import numpy as np
from bpy.app.handlers import persistent
from bpy_extras.view3d_utils import location_3d_to_region_2d, region_2d_to_origin_3d, region_2d_to_vector_3d
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector

from . import physics

FORWARD = physics.FORWARD
UP = physics.UP

TYRE = physics.TYRE
STRUT = physics.STRUT
SAG = (0.3, 0.85, 1.0)
GROUND = (0.25, 0.85, 0.35)
WARN = (1.0, 0.25, 0.2)
TEXT = (0.9, 0.9, 0.9)
MASS = (0.95, 0.95, 0.95)
SURFACE = (0.35, 0.75, 1.0)
CONTROL = (1.0, 0.6, 0.9)
ROLE_COLOURS = {"Weight": (0.45, 0.6, 1.0), "Thrust": (0.35, 0.95, 0.45), "Drag": (1.0, 0.45, 0.3)}
PROPELLER = (0.8, 0.8, 1.0)
EYE = (1.0, 1.0, 0.5)
SOUND = (0.7, 0.6, 1.0)
PLATE = (0.5, 1.0, 0.9)
HIDDEN = (1.0, 0.4, 0.75)
PLATE_FRONT_M = 0.003  # a plate drawn this far in front of its face, so the panel doesn't cover it
POINT_COLOURS = {"Seat": (1.0, 0.75, 0.3), "Grip": (0.4, 1.0, 0.8), "Foot": (0.4, 0.8, 1.0), "Camera": EYE,
                 "Attach": (0.85, 0.85, 0.85)}
FORCE_LENGTH_M = 1.2  # a force arrow at full scale
SPOT_LENGTH_M = 2.0   # a spot's cone drawn with sides this long at most
EYE_FOV_DEG, EYE_ASPECT, EYE_DEPTH_M = 60.0, 16.0 / 9.0, 0.6

_handles = []
_cache = {"mesh_key": None, "meshes": [], "plane_key": None, "lowest": None}


# The legs and the ground ---------------------------------------------------------------------------------------------

def is_gear(obj) -> bool:
    return physics.BY_ID["gear"].matches(obj)


def gear_legs(scene) -> list:
    return physics.physics_objects("gear")


def _get(obj, field):
    return physics.get(obj, "fm." + field)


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


# Shapes --------------------------------------------------------------------------------------------------------------

def circle(centre, u, v, radius, segments=32) -> list:
    """A circle as line segments (pairs of points) in the plane of u and v."""
    pts = [centre + (u * math.cos(2 * math.pi * i / segments) + v * math.sin(2 * math.pi * i / segments)) * radius
           for i in range(segments)]
    return [c for i in range(segments) for c in (pts[i], pts[(i + 1) % segments])]


def arrow(start, end, side, head=0.15) -> list:
    """A line from start to end with a two-stroke head, in the plane of the line and `side`."""
    d = end - start
    if d.length < 1e-9:
        return []
    back = d.normalized() * min(head, d.length * 0.4)
    s = side.normalized() * min(head, d.length * 0.4) * 0.5
    return [start, end, end, end - back + s, end, end - back - s]


def box_edges(corners) -> list:
    """The 12 edges of a box given its 8 corners in Blender's bound_box order."""
    edges = ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7))
    return [corners[i] for e in edges for i in e]


def _axes(obj):
    m = obj.matrix_world.normalized()
    r = m.to_3x3()
    return m.translation.copy(), r.col[0].normalized(), r.col[1].normalized(), r.col[2].normalized()


def _local_box(obj):
    """A mesh's bounding box in its local axes: (min, max)."""
    corners = [Vector(c) for c in obj.bound_box]
    return (Vector((min(c.x for c in corners), min(c.y for c in corners), min(c.z for c in corners))),
            Vector((max(c.x for c in corners), max(c.y for c in corners), max(c.z for c in corners))))


def capsule_lines(matrix, radius, half_height, segments=24) -> list:
    """A capsule along local Z: its two rims, four side lines and the end caps' arcs."""
    out = []
    x, y, z = (Vector(matrix.col[i][:3]).normalized() for i in range(3))
    centre = matrix.translation
    for sign in (1.0, -1.0):
        ring = centre + z * half_height * sign
        out += circle(ring, x, y, radius, segments)
        for side in (x, y):
            arc = [ring + (side * math.cos(math.pi * i / segments) + z * sign * math.sin(math.pi * i / segments))
                   * radius for i in range(segments + 1)]
            out += [c for i in range(segments) for c in (arc[i], arc[i + 1])]
    for side in (x, -x, y, -y):
        out += [centre + side * radius + z * half_height, centre + side * radius - z * half_height]
    return out


# Drawing -------------------------------------------------------------------------------------------------------------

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


def _disc(centre, u, v, radius, colour, alpha, segments=48):
    pts = [centre] + [centre + (u * math.cos(2 * math.pi * i / segments) + v * math.sin(2 * math.pi * i / segments))
                      * radius for i in range(segments)]
    _tris(pts, [(0, 1 + i, 1 + (i + 1) % segments) for i in range(segments)], colour, alpha)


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
    gpu.state.depth_test_set("NONE")


def _draw_leg(leg, w):
    side = leg["x"].cross(leg["z"]).normalized()  # the axle
    # the tyre at full extension (faint) and at the static sag (bright), in the wheel's plane
    _lines(circle(leg["centre"], leg["x"], leg["z"], leg["radius"]), TYRE, 1.0 * w, 0.35)
    _lines(circle(leg["static"], leg["x"], leg["z"], leg["radius"]), TYRE, 2.0 * w, 0.95)
    # the strut's travel, from full extension to full compression, with end ticks
    top = leg["centre"] + leg["z"] * leg["travel"]
    tick = leg["radius"] * 0.5
    _lines([leg["centre"], top, top - side * tick, top + side * tick,
            leg["centre"] - side * tick, leg["centre"] + side * tick], STRUT, 3.0 * w)
    # the static sag on the strut, and the contact point
    _lines([leg["static"] - side * tick * 1.4, leg["static"] + side * tick * 1.4], SAG, 2.5 * w)
    c, r = leg["contact"], leg["radius"] * 0.25
    _lines([c - leg["x"] * r, c + leg["x"] * r, c - side * r, c + side * r], GROUND, 2.0 * w)


def _draw_mass(obj, w):
    o, x, y, z = _axes(obj)
    r = 0.15
    _lines(circle(o, x, y, r) + circle(o, x, z, r) + circle(o, y, z, r), MASS, 1.5 * w)
    _lines([o - x * r * 1.4, o + x * r * 1.4, o - y * r * 1.4, o + y * r * 1.4, o - z * r * 1.4, o + z * r * 1.4],
           MASS, 1.0 * w)
    # the CG symbol's dark quarters, in the side plane
    for q in (0, 2):
        a0, a1 = q * math.pi / 2, (q + 1) * math.pi / 2
        pts = [o] + [o + (y * math.cos(a0 + (a1 - a0) * i / 8) + z * math.sin(a0 + (a1 - a0) * i / 8)) * r
                     for i in range(9)]
        _tris(pts, [(0, i, i + 1) for i in range(1, 9)], (0.1, 0.1, 0.1), 0.85)


def _draw_force(obj, w):
    o, x, y, z = _axes(obj)
    colour = ROLE_COLOURS.get(physics.get(obj, "fm.role"), TEXT)
    _lines(arrow(o, o + x * FORCE_LENGTH_M, y if abs(x.dot(UP)) > 0.9 else z, 0.2), colour, 3.0 * w)


def panel_station(panel):
    """A panel's outline (4 corners in its own plane), its force station (at chordFraction from the leading edge,
    the panel's local +X) and its lift axis (local Z)."""
    low, high = _local_box(panel)
    m = panel.matrix_world
    zmid = (low.z + high.z) / 2.0
    corners = [m @ Vector((a, b, zmid)) for a, b in ((high.x, low.y), (high.x, high.y), (low.x, high.y),
                                                     (low.x, low.y))]
    fraction = float(physics.get(panel, "fm.chordFraction"))
    station = m @ Vector((high.x - (high.x - low.x) * fraction, (low.y + high.y) / 2.0, zmid))
    lift = (m.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
    return corners, station, lift


def _draw_panel(panel, w):
    corners, station, lift = panel_station(panel)
    colour = CONTROL if physics.get(panel, "fm.modulator") else SURFACE
    _lines([c for i in range(4) for c in (corners[i], corners[(i + 1) % 4])], colour, 1.5 * w)
    _lines([corners[0], corners[1]], colour, 3.0 * w)  # the leading edge
    side = (corners[1] - corners[0]).normalized()
    _lines(arrow(station, station + lift * 0.4, side, 0.08), colour, 2.0 * w)
    r = 0.06
    _lines([station - side * r, station + side * r], colour, 2.0 * w)


def _draw_surface(obj, w):
    o, x, y, z = _axes(obj)
    _lines(arrow(o, o + x * 0.5, z, 0.1) + [o, o + y * 0.3], SURFACE, 1.5 * w, 0.8)


def _draw_strike(obj, w):
    m = obj.matrix_world
    if physics.get(obj, "fm.shape") == "capsule":
        low, high = _local_box(obj)
        size = high - low
        centre = m @ ((low + high) / 2.0)
        scale = m.to_scale()
        axes = m.to_3x3().normalized().to_4x4()
        axes.translation = centre
        radius = max(size.x * scale.x, size.y * scale.y) / 2.0
        half_height = max(size.z * scale.z / 2.0 - radius, 0.0)
        _lines(capsule_lines(axes, radius, half_height), WARN, 2.0 * w)
    else:
        _lines(box_edges([m @ Vector(c) for c in obj.bound_box]), WARN, 2.0 * w)


def spot_cone(obj):
    """A spot light's cone as drawn: the apex, its axes (the beam along local X), and for the outer and inner cones
    the distance along the beam and the radius of their rims; the sides are SPOT_LENGTH_M long (the reach when
    shorter), so a wide cone stays near its lens."""
    o, x, y, z = _axes(obj)
    side = min(float(physics.get(obj, "fm.attenuationM")), SPOT_LENGTH_M)
    rims = []
    for key in ("fm.outerConeDeg", "fm.innerConeDeg"):
        angle = math.radians(min(float(physics.get(obj, key)), 80.0))
        rims.append((side * math.cos(angle), side * math.sin(angle)))
    return o, x, y, z, rims[0], rims[1]


def _draw_light(obj, w):
    colour = tuple(physics.get(obj, "fm.color"))
    if physics.get(obj, "fm.kind") == "spot":
        o, x, y, z, (along, outer), (inner_along, inner) = spot_cone(obj)
        end = o + x * along
        rim = circle(end, y, z, outer)
        _lines(rim + [o, end + y * outer, o, end - y * outer, o, end + z * outer, o, end - z * outer],
               colour, 1.5 * w, 0.8)
        _lines(circle(o + x * inner_along, y, z, inner), colour, 1.0 * w, 0.45)
    else:
        o, x, y, z = _axes(obj)
        r = float(physics.get(obj, "fm.glowSizeM"))
        _disc(o, y, z, r, colour, 0.35)
        _lines(circle(o, y, z, r) + circle(o, x, y, r) + circle(o, x, z, r), colour, 1.5 * w, 0.9)
        _lines(arrow(o, o + x * max(r * 2.0, 0.1), y, r * 0.5), colour, 1.0 * w, 0.8)


def _draw_propeller(obj, w):
    o, x, y, z = _axes(obj)
    r = float(physics.get(obj, "fm.radiusM"))
    _disc(o, x, z, r, PROPELLER, 0.12)  # Blender's circle empty lies in the local XZ plane: Y is the shaft
    _lines(circle(o, x, z, r, 64), PROPELLER, 1.5 * w, 0.9)
    _lines([o - y * 0.3, o + y * 0.3], PROPELLER, 2.0 * w)


def eye_frustum(obj):
    """The eye point's view: its origin and the four corners of a rectangle EYE_DEPTH_M ahead (local X)."""
    o, x, y, z = _axes(obj)
    half_w = EYE_DEPTH_M * math.tan(math.radians(EYE_FOV_DEG / 2.0))
    half_h = half_w / EYE_ASPECT
    centre = o + x * EYE_DEPTH_M
    return o, [centre + y * a * half_w + z * b * half_h for a, b in ((1, 1), (-1, 1), (-1, -1), (1, -1))], z


def _draw_eye(obj, w):
    o, corners, up = eye_frustum(obj)
    rim = [c for i in range(4) for c in (corners[i], corners[(i + 1) % 4])]
    top = (corners[0] + corners[1]) / 2.0
    _lines(rim + [c for corner in corners for c in (o, corner)] + [top, top + up * 0.06], EYE, 1.5 * w)


def _draw_sound(obj, w):
    o, x, y, z = _axes(obj)
    falloff = float(physics.get(obj, "snd.falloffM"))
    _lines(circle(o, x, y, 0.08) + [o, o + z * 0.12], SOUND, 2.0 * w)
    if falloff > 0 and obj.select_get():  # often hundreds of metres: drawn for a selected sound only
        _lines(circle(o, x, y, falloff, 64) + circle(o, x, z, falloff, 64) + circle(o, y, z, falloff, 64),
               SOUND, 1.0, 0.6)


def seat_of(point):
    """The Seat point a grip or foot belongs to, or None."""
    seat = bpy.data.objects.get("Point." + str(point.get("point.seat", "")))
    return seat if seat is not None and seat.get("point.kind") == "Seat" else None


def _draw_point(obj, w):
    o, x, y, z = _axes(obj)
    kind = physics.get(obj, "point.kind")
    colour = POINT_COLOURS.get(kind, TEXT)
    size = 0.3 if kind == "Seat" else 0.15
    _lines(arrow(o, o + x * size, z, size * 0.3) + [o, o + z * size * 0.5], colour, 2.0 * w)
    if kind == "Seat":  # the seat pan under the character's root
        _lines(circle(o, x, y, 0.12), colour, 1.0 * w, 0.6)
    seat = seat_of(obj) if kind in ("Grip", "Foot") else None
    if seat is not None:
        _lines([o, seat.matrix_world.translation], colour, 1.0 * w, 0.5)


def plate_corners(obj):
    """A plate's rectangle as drawn: its four corners (bottom left, bottom right, top right, top left, seen from the
    front) in its local XZ plane, PLATE_FRONT_M in front of the face (local -Y)."""
    o, x, y, z = _axes(obj)
    centre = o - y * PLATE_FRONT_M
    w, h = physics.get(obj, "plate.widthM") / 2.0, physics.get(obj, "plate.heightM") / 2.0
    return [centre - x * w - z * h, centre + x * w - z * h, centre + x * w + z * h, centre - x * w + z * h]


def hidden_parts(obj) -> list:
    """The objects a plate hides that exist."""
    return [bpy.data.objects[n] for n in physics.plate_hides(obj) if n in bpy.data.objects]


def _draw_plate(obj, w):
    corners = plate_corners(obj)
    _lines([corners[i] for i in (0, 1, 1, 2, 2, 3, 3, 0)], PLATE, 2.0 * w)
    _tris(corners, [(0, 1, 2), (0, 2, 3)], PLATE, 0.12 * w)
    if obj.select_get():  # what the widget replaces
        for part in hidden_parts(obj):
            _lines(box_edges([part.matrix_world @ Vector(c) for c in part.bound_box]), HIDDEN, 1.5, 0.9)


DRAW = {"mass": _draw_mass, "surface": _draw_surface, "panel": _draw_panel, "force": _draw_force,
        "strike": _draw_strike, "light": _draw_light, "propeller": _draw_propeller, "eye": _draw_eye,
        "sound": _draw_sound, "point": _draw_point, "plate": _draw_plate}
# Kinds labelled when not selected too: a plate's widget is how plates tell apart
ALWAYS_LABELLED = ("plate",)


def _draw_view():
    context = bpy.context
    settings = context.scene.acpack
    gpu.state.blend_set("ALPHA")
    if settings.show_gear or settings.show_ground:
        gears = gear_legs(context.scene)
        plane = ground_plane([leg_state(g) for g in gears]) if gears else None
        if settings.show_ground and plane:
            _draw_ground(plane)
        gpu.state.depth_test_set("NONE")
        if settings.show_gear:
            down = -plane[1] if plane else None
            for g in gears:
                _draw_leg(leg_state(g, down), 2.0 if g.select_get() else 1.0)
    gpu.state.depth_test_set("NONE")
    for kind in physics.KINDS:
        if kind.id in DRAW and getattr(settings, kind.toggle):
            for obj in physics.physics_objects(kind.id):
                DRAW[kind.id](obj, 2.0 if obj.select_get() else 1.0)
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


def label(obj):
    """What a Physics object's label says: (where, first line, second line, colour)."""
    kind = physics.kind_of(obj)
    g = lambda key: physics.get(obj, key)  # noqa: E731
    o = obj.matrix_world.translation
    short = obj.name.partition(".")[2] or obj.name
    if kind.id == "gear":
        leg = leg_state(obj)
        return (leg["centre"] + leg["z"] * leg["travel"], short,
                f"travel {leg['travel']:.3f} · sag {leg['sag']:.3f} · tyre r {leg['radius']:.3f} m", TYRE)
    if kind.id == "mass":
        inertia = " ".join(f"{v:.0f}" for v in g("fm.inertia"))
        return o, "Centre of mass", f"{g('fm.massKg'):.1f} kg · inertia {inertia} kg·m²", MASS
    if kind.id == "surface":
        return o, short, f"polar {g('fm.polar')} · incidence {g('fm.incidenceDeg'):.1f}°", SURFACE
    if kind.id == "panel":
        corners, station, _lift = panel_station(obj)
        low, high = _local_box(obj)
        scale = obj.matrix_world.to_scale()
        chord, span = (high.x - low.x) * scale.x, (high.y - low.y) * scale.y
        modulator = g("fm.modulator")
        return (station, short, f"{chord:.2f} × {span:.2f} m" + (f" · {modulator}" if modulator else ""),
                CONTROL if modulator else SURFACE)
    if kind.id == "force":
        x = obj.matrix_world.to_3x3().col[0].normalized()
        return (o + x * FORCE_LENGTH_M, short, f"{g('fm.role')} · full scale {g('fm.fullScaleN'):.0f} N",
                ROLE_COLOURS.get(g("fm.role"), TEXT))
    if kind.id == "strike":
        return o, short, g("fm.shape"), WARN
    if kind.id == "light":
        blink = g("fm.blink")
        what = f"spot · reach {g('fm.attenuationM'):.0f} m" if g("fm.kind") == "spot" else "marker"
        return o, short, what + (f" · {blink} {g('fm.cycleSeconds'):.1f} s" if blink else ""), \
            tuple(min(1.0, c + 0.3) for c in g("fm.color"))
    if kind.id == "propeller":
        return o, "Propeller disc", f"{g('fm.joint') or 'no joint'} · r {g('fm.radiusM'):.3f} m · " \
                                    f"blur from {g('fm.blurRpm'):.0f} rpm", PROPELLER
    if kind.id == "eye":
        return o, "Eye point", "", EYE
    if kind.id == "point":
        what = physics.get(obj, "point.kind")
        if what == "Seat":
            what += f" · {physics.get(obj, 'point.role')}"
        elif what in ("Grip", "Foot"):
            what += f" · {'left' if physics.get(obj, 'point.side') == 'L' else 'right'} · {physics.get(obj, 'point.seat')}"
        node = obj.parent.name if obj.parent is not None else ""
        return o, short, what + (f" · on {node}" if node else ""), POINT_COLOURS.get(physics.get(obj, "point.kind"), TEXT)
    if kind.id == "plate":
        hides = physics.plate_hides(obj)
        size = f"{g('plate.widthM'):.3f} × {g('plate.heightM'):.3f} m"
        return o, g("plate.widget") or f"{short} (no widget)",             size + (f" · hides {len(hides)} part{'s' if len(hides) != 1 else ''}" if hides else ""), PLATE
    if kind.id == "sound":
        mode = ("loop", "one-shot", "while changing")[int(g("snd.mode")) % 3]
        falloff = g("snd.falloffM")
        return o, short, f"{g('snd.channel')} · {mode} · " + (f"falloff {falloff:.0f} m" if falloff else "2D"), SOUND
    return o, short, "", TEXT


def _draw_pixel():
    context = bpy.context
    settings = context.scene.acpack
    region, rv3d = context.region, context.region_data
    if settings.show_labels:  # the selected objects' only: the others would pile up
        for kind in physics.KINDS:
            if not getattr(settings, kind.toggle):
                continue
            for obj in physics.physics_objects(kind.id):
                selected = obj.select_get()
                if not selected and kind.id not in ALWAYS_LABELLED:
                    continue
                at, first, second, colour = label(obj)
                xy = location_3d_to_region_2d(region, rv3d, at)
                if xy is None:
                    continue
                _text(xy.x + 10, xy.y + 4, first, colour, 13 if selected else 11)
                if second and selected:
                    _text(xy.x + 10, xy.y - 12, second, TEXT, 11)
    if settings.show_ground:
        gears = gear_legs(context.scene)
        if not gears:
            return
        x, y = 60, region.height - 120  # under the view's own text
        plane = ground_plane([leg_state(g) for g in gears])
        if plane is None:
            _text(x, y, "Ground: needs three gear legs", WARN, 13)
            return
        _text(x, y, "On the ground: " + attitude_text(*attitude(plane[1])), GROUND, 13)
        lowest = lowest_part(plane, [leg_state(g, -plane[1]) for g in gears])
        if lowest:
            name, h = lowest
            colour = WARN if h < 0.05 else TEXT
            what = "below the ground" if h < 0 else "above the ground"
            _text(x, y - 18, f"Lowest part not at a wheel: {name}, {abs(h):.3f} m {what}", colour, 12)


def _redraw(_self=None, context=None):
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


# Handles -------------------------------------------------------------------------------------------------------------

HANDLE_SNAP_M = 0.005  # with Ctrl held
HANDLE_PRECISE = 0.1   # with Shift held


def _active():
    """The active object when it is a Physics object whose kind has handles, shown."""
    obj = bpy.context.active_object
    kind = physics.kind_of(obj)
    if kind is None or not kind.handles or not getattr(bpy.context.scene.acpack, kind.toggle):
        return None, None
    return obj, kind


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


class ACPACK_GT_length(bpy.types.Gizmo):
    """An arrow at the end of a length (a strut's travel, a tyre's radius, a glow, a falloff), dragged along it.
    Released, the change is one undo step (Blender doesn't record gizmo drags); Esc or right-click puts it back."""
    bl_idname = "ACPACK_GT_length"
    __slots__ = ("handle", "origin", "axis", "initial", "t0")

    def setup(self):
        self.use_draw_modal = True
        self.handle = None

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
        obj, _kind = _active()
        if obj is None or self.handle is None:
            return {"CANCELLED"}
        frame = obj.matrix_world.normalized()
        self.origin = frame.translation.copy()
        self.axis = (frame.to_3x3() @ self.handle.along).normalized()
        self.initial = float(physics.get(obj, self.handle.key))
        self.t0 = self._t(context, event)
        return {"RUNNING_MODAL"} if self.t0 is not None else {"CANCELLED"}

    def modal(self, context, event, tweak):
        obj, _kind = _active()
        t = self._t(context, event)
        if obj is not None and t is not None:
            scale = self.handle.scale  # the arrow moves `scale` of the value
            physics.set_value(obj, self.handle.key, drag_value(self.initial, self.t0 / scale, t / scale,
                                                               self.handle.minimum, "PRECISE" in tweak,
                                                               "SNAP" in tweak))
            context.area.header_text_set(
                f"{obj.name} {self.handle.label}: {physics.get(obj, self.handle.key):.4f} m")
        return {"RUNNING_MODAL"}

    def exit(self, context, cancel):
        context.area.header_text_set(None)
        obj, _kind = _active()
        if obj is None:
            return
        if cancel:
            physics.set_value(obj, self.handle.key, self.initial)
        elif abs(float(physics.get(obj, self.handle.key)) - self.initial) > 1e-9:
            bpy.ops.ed.undo_push(message=f"{obj.name} {self.handle.label}")


class ACPACK_GGT_physics(bpy.types.GizmoGroup):
    """Drag the active Physics object's lengths"""
    bl_idname = "ACPACK_GGT_physics"
    bl_label = "Physics Handles"
    bl_space_type = "VIEW_3D"
    bl_region_type = "WINDOW"
    bl_options = {"3D", "PERSISTENT"}
    POOL = 2  # the most handles a kind has

    @classmethod
    def poll(cls, context):
        return _active()[0] is not None

    def setup(self, context):
        self.pool = []
        for _ in range(self.POOL):
            gz = self.gizmos.new(ACPACK_GT_length.bl_idname)
            gz.alpha, gz.alpha_highlight, gz.scale_basis = 0.7, 1.0, 0.15
            self.pool.append(gz)

    def draw_prepare(self, context):
        obj, kind = _active()
        if obj is None:
            return
        frame = obj.matrix_world.normalized()
        for i, gz in enumerate(self.pool):
            handle = kind.handles[i] if i < len(kind.handles) else None
            gz.hide = handle is None
            if handle is None or gz.is_modal:
                continue
            gz.handle = handle
            gz.color = handle.colour
            gz.color_highlight = tuple(min(1.0, c + 0.25) for c in handle.colour)
            # the arrow at the end of its length, pointing along it
            along = handle.along.normalized()
            turn = Vector((0.0, 0.0, 1.0)).rotation_difference(along).to_matrix().to_4x4()
            at = along * float(physics.get(obj, handle.key)) * handle.scale
            gz.matrix_basis = frame @ Matrix.Translation(at) @ turn


# The panel ------------------------------------------------------------------------------------------------------------

class ACPACK_PT_physics_display(bpy.types.Panel):
    bl_label = "Physics"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Aircraft"

    def draw(self, context):
        settings = context.scene.acpack
        grid = self.layout.grid_flow(columns=4, even_columns=True, align=True)
        for name in TOGGLES:
            grid.prop(settings, name, toggle=True)
        obj = context.active_object
        kind = physics.kind_of(obj)
        if kind is not None:
            box = self.layout.box()
            box.label(text=f"{obj.name} ({kind.label})", icon=kind.icon)
            col = box.column(align=True)
            for field in kind.fields:
                if field.show is None or field.show(obj):
                    col.prop(obj, field.prop)
            if kind.id == "sound":
                for key, what in (("snd.pitch", "Pitch"), ("snd.volume", "Volume")):
                    pairs = list(obj.get(key, []))
                    text = ", ".join(f"{pairs[i]:g}→{pairs[i + 1]:g}" for i in range(0, len(pairs) - 1, 2))
                    box.label(text=f"{what}: {text or 'flat'}")
            if kind.id == "panel":
                low, high = _local_box(obj)
                scale = obj.matrix_world.to_scale()
                box.label(text=f"Chord {(high.x - low.x) * scale.x:.3f} m, span {(high.y - low.y) * scale.y:.3f} m "
                               "(the box's size)")
        if settings.show_ground:
            gears = gear_legs(context.scene)
            plane = ground_plane([leg_state(g) for g in gears])
            if plane:
                col = self.layout.column(align=True)
                col.label(text="On the ground: " + attitude_text(*attitude(plane[1])))
                lowest = lowest_part(plane, [leg_state(g, -plane[1]) for g in gears])
                if lowest:
                    col.label(text=f"Lowest other part: {lowest[0]}, {lowest[1]:.3f} m",
                              icon="ERROR" if lowest[1] < 0.05 else "NONE")


# The show toggles, in the panel's order: the kinds' and the ground and labels
TOGGLES = ("show_gear", "show_ground", "show_mass", "show_surfaces", "show_forces", "show_strikes", "show_lights",
           "show_propeller", "show_eye", "show_sounds", "show_points", "show_plates", "show_labels")
CLASSES = (ACPACK_GT_length, ACPACK_GGT_physics, ACPACK_PT_physics_display)


def register():
    physics.register()
    for cls in CLASSES:
        bpy.utils.register_class(cls)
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
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    physics.unregister()
