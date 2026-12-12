# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The Physics collection's kinds as a component library (docs/blender-scene.md §4): for each kind, how its objects
are named, its fields (typed Object properties over the fm.* and snd.* custom properties, with the exporter's
defaults), its Add > Aircraft Pack entries and the sizes its handles drag. overlays.py draws them.
"""

import json
import re
from pathlib import Path

import bpy
from bpy.props import EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, StringProperty
from mathutils import Matrix, Vector

from . import layout, rig

FORWARD, UP, PORT = layout.FORWARD, layout.UP, layout.PORT
EVENTS = ("event.stallWarning", "event.touchdown", "event.gearScrape", "event.crash", "event.brake")
BLINKS = ("beacon", "strobe")
STRIKE_PARTS = ("WingTipL", "WingTipR", "Fin", "Tail", "Propeller", "CockpitTop")
# The app's cockpit widgets a plate can show (the ones a light single's panel has); any other id may be typed
WIDGETS = ("AirspeedIndicator", "AttitudeIndicator", "Altimeter", "HeadingIndicator", "VerticalSpeedIndicator",
           "Tachometer")
PLATE_SIZE_M = 0.08  # a 3 1/8 in instrument's face


# Fields ---------------------------------------------------------------------------------------------------------------

class Field:
    """One fm.* or snd.* value of a kind, shown typed in the sidebar as the Object property `prop`."""

    def __init__(self, key, label, type="float", default=0.0, unit="NONE", minimum=None, maximum=None, items=None,
                 description="", prop=None, show=None, display_size=False, search=None, digits=None):
        self.key, self.label, self.type, self.default = key, label, type, default
        self.unit, self.minimum, self.maximum, self.items = unit, minimum, maximum, items
        self.description, self.show, self.display_size, self.search = description, show, display_size, search
        self.digits = digits if digits is not None else (4 if unit == "LENGTH" else 6)
        stem = key.split(".", 1)[1] if key.startswith("fm.") else key.replace(".", "_")
        self.prop = prop or "acpack_" + re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", stem.replace(".", "_")).lower()

    def read(self, obj):
        """The stored value, the default when missing (a length shown as the empty's size falls back to it)."""
        value = obj.get(self.key)
        if value is None:
            if self.display_size and obj.type == "EMPTY":
                return float(obj.empty_display_size)
            return self.default
        if self.type in ("vector", "color"):
            return tuple(float(v) for v in value)
        return value

    def write(self, obj, value):
        if self.type == "float":
            value = round(float(value), self.digits)
            if self.minimum is not None:
                value = max(self.minimum, value)
            if self.maximum is not None:
                value = min(self.maximum, value)
        elif self.type == "int":
            value = int(value)
        elif self.type in ("vector", "color"):
            value = [round(float(v), 6) for v in value]
        elif self.type == "string":
            value = str(value)
        obj[self.key] = value
        if self.display_size and obj.type == "EMPTY":
            obj.empty_display_size = obj[self.key]


def _search_tables(self, context, text):
    try:
        names = json.loads(bpy.data.texts["fm.tables.json"].as_string()).keys()
    except (KeyError, ValueError):
        names = ()
    pairs = sorted(n[:-3] for n in names if n.endswith(".cl") and n[:-3] + ".cd" in names)
    return [n for n in ["analytic", *pairs] if text.lower() in n.lower()]


def _search_surface_channels(self, context, text):
    return [c for c in rig.CHANNELS if c.startswith("surface.") and text.lower() in c.lower()]


def _search_channels(self, context, text):
    names = sorted({*rig.CHANNELS, *EVENTS, *rig.scene_channels(context.scene)})
    return [c for c in names if text.lower() in c.lower()]


def _search_spin_joints(self, context, text):
    return sorted(o.name for o in bpy.data.objects
                  if rig.is_joint(o) and o.get("rig.kind") == "spin" and text.lower() in o.name.lower())


def _search_blinks(self, context, text):
    return [b for b in BLINKS if text.lower() in b]


def _search_sounds(self, context, text):
    folder = Path(bpy.path.abspath("//sounds")) if bpy.data.filepath else None
    if folder is None or not folder.is_dir():
        return []
    return sorted(p.name for p in folder.glob("*.wav") if text.lower() in p.name.lower())


def _search_seats(self, context, text):
    return sorted(o.name[6:] for o in physics_objects("point", visible=False)
                  if o.get("point.kind") == "Seat" and text.lower() in o.name.lower())


def _search_widgets(self, context, text):
    used = {str(o.get("plate.widget", "")) for o in physics_objects("plate", visible=False)}
    return sorted(w for w in {*WIDGETS, *used} if w and text.lower() in w.lower())


def _search_parts(self, context, text):
    """The parts a plate hides, separated by commas: the Exterior and Cockpit objects, completing the last name."""
    done, _comma, last = text.rpartition(",")
    head = [n.strip() for n in done.split(",") if n.strip()]
    names = sorted({o.name for c in layout.exported_collections(context.scene) for o in c.objects} - set(head))
    prefix = ", ".join(head) + (", " if head else "")
    return [prefix + n for n in names if last.strip().lower() in n.lower()]


def plate_hides(obj) -> list:
    """The parts a plate hides, from its comma-separated plate.hides."""
    return [n.strip() for n in str(obj.get("plate.hides", "")).split(",") if n.strip()]


POINT_KINDS = (("Seat", "Seat", "where a character sits: its origin the character's root as posed"),
               ("Grip", "Grip", "where a seated character's hand goes, for the runtime IK"),
               ("Foot", "Foot", "where a seated character's foot goes, for the runtime IK"),
               ("Camera", "Camera", "a camera target"),
               ("Attach", "Attach", "a free attach point"))


def _is_spot(obj):
    return obj.get("fm.kind", "marker") == "spot"


def _is_analytic(obj):
    return obj.get("fm.polar", "analytic") == "analytic"


FIELDS = {f.key: f for f in (
    Field("fm.massKg", "Mass", unit="MASS", minimum=0.0, description="at maximum take-off weight", digits=3),
    Field("fm.inertia", "Inertia", "vector", (0.0, 0.0, 0.0), description="Ixx, Iyy, Izz in kg·m² at that mass"),
    # Surfaces and their panels
    Field("fm.incidenceDeg", "Incidence", description="rigging incidence, degrees"),
    Field("fm.dynamicPressureRatio", "Dynamic pressure ratio", default=1.0, minimum=0.0,
          description="the fraction of the dynamic pressure reaching the surface"),
    Field("fm.downwashRetained", "Downwash retained", default=1.0, minimum=0.0, description="1 − dε/dα"),
    Field("fm.sweepDeg", "Sweep", description="degrees; 0 derives it from the panels"),
    Field("fm.aspectRatioOverride", "Aspect ratio override", minimum=0.0, description="0 derives it from the panels"),
    Field("fm.polar", "Polar", "string", "analytic", search=_search_tables,
          description="a table pair of fm.tables.json (wing for wing.cl and wing.cd), or analytic"),
    *(Field(f"fm.polar.{name}", label, default=layout.TAIL_POLAR[name], show=_is_analytic)
      for name, label in (("liftSlopePerDeg", "Lift slope per degree"), ("zeroLiftAlphaDeg", "Zero-lift α"),
                          ("stallAlphaDeg", "Stall α"), ("postStallLiftFraction", "Post-stall lift fraction"),
                          ("postStallWidthDeg", "Post-stall width"), ("profileCd", "Profile Cd"),
                          ("postStallCd", "Post-stall Cd"), ("oswald", "Oswald efficiency"), ("cm0", "Cm0"))),
    Field("fm.chordFraction", "Chord fraction", default=0.25, minimum=0.0, maximum=1.0,
          description="the force station's place from the leading edge"),
    Field("fm.modulator", "Modulator", "string", "", search=_search_surface_channels,
          description="the surface.* channel whose deflection shifts this panel's α, or empty"),
    Field("fm.controlAlphaEffectiveness", "Control α effectiveness", default=0.5,
          description="α shift per degree of deflection"),
    Field("fm.fullScaleN", "Full scale", default=1000.0, minimum=0.0, digits=1,
          description="newtons at which the force arrow is drawn full length"),
    # Forces
    Field("fm.role", "Role", "enum", "Weight", items=("Weight", "Drag", "Thrust")),
    # Gear legs: the names kept from the first version of the panel
    Field("fm.tireRadiusM", "Tyre radius", unit="LENGTH", default=0.2, minimum=0.01, prop="acpack_tire_radius",
          display_size=True),
    Field("fm.travelM", "Travel", unit="LENGTH", default=0.15, minimum=0.0, prop="acpack_travel",
          description="the strut's travel from full extension to full compression"),
    Field("fm.staticSagM", "Static sag", unit="LENGTH", default=0.05, minimum=0.0, prop="acpack_static_sag",
          description="the strut's compression at rest under the aircraft's weight"),
    Field("fm.dampingRatio", "Damping ratio", default=0.5, minimum=0.0, prop="acpack_damping"),
    Field("fm.steer", "Steering", "enum", 0, items=((0, "Locked", "the wheel doesn't turn"),
                                                     (1, "Steered", "turned by the rudder pedals"),
                                                     (2, "Castor", "turns freely")), prop="acpack_steer"),
    Field("fm.maxSteerDeg", "Max steer", minimum=0.0, maximum=90.0, prop="acpack_max_steer",
          show=lambda o: int(o.get("fm.steer", 0)) != 0),
    Field("fm.brakeChannel", "Brake channel", "int", -1, minimum=-1, maximum=7, prop="acpack_brake",
          description="the brake channel this wheel answers, -1 for none"),
    Field("fm.maxBrakeForceN", "Max brake force", default=4000.0, minimum=0.0, digits=1,
          show=lambda o: int(o.get("fm.brakeChannel", -1)) >= 0),
    Field("fm.frictionMu", "Friction μ", default=0.7, minimum=0.0),
    Field("fm.rollingResistance", "Rolling resistance", default=0.02, minimum=0.0),
    # Strike shapes
    Field("fm.shape", "Shape", "enum", "box", items=("box", "capsule")),
    # Lights
    Field("fm.kind", "Kind", "enum", "marker", items=(("marker", "Marker", "a glow seen from outside"),
                                                       ("spot", "Spot", "a beam lighting what it points at"))),
    Field("fm.color", "Colour", "color", (1.0, 1.0, 1.0)),
    Field("fm.strength", "Strength", default=1.0, minimum=0.0),
    Field("fm.blink", "Blink", "string", "", search=_search_blinks, description="a blink curve, empty for steady"),
    Field("fm.cycleSeconds", "Cycle", minimum=0.0, description="seconds per blink cycle",
          show=lambda o: bool(o.get("fm.blink"))),
    Field("fm.glowScale", "Glow scale", default=1.0, minimum=0.0, show=lambda o: not _is_spot(o)),
    Field("fm.glowSizeM", "Glow size", unit="LENGTH", default=0.15, minimum=0.0, show=lambda o: not _is_spot(o)),
    Field("fm.maxIntensity", "Max intensity", default=1.0, minimum=0.0, show=_is_spot),
    Field("fm.innerConeDeg", "Inner cone", default=20.0, minimum=0.0, maximum=80.0, show=_is_spot,
          description="half-angle, degrees"),
    Field("fm.outerConeDeg", "Outer cone", default=35.0, minimum=0.0, maximum=80.0, show=_is_spot,
          description="half-angle, degrees"),
    Field("fm.attenuationM", "Reach", unit="LENGTH", default=30.0, minimum=0.0, show=_is_spot,
          description="the distance at which the beam fades out"),
    # Propeller disc
    Field("fm.joint", "Spinning joint", "string", "", search=_search_spin_joints),
    Field("fm.radiusM", "Radius", unit="LENGTH", default=0.95, minimum=0.01, display_size=True),
    Field("fm.blurRpm", "Blur from", default=1000.0, minimum=0.0, digits=1,
          description="rpm at which the blur disc replaces the blades"),
    # Sounds
    Field("snd.source", "Source", "string", "", search=_search_sounds,
          description="a file in the sounds/ folder beside the .blend, or app:<id>"),
    Field("snd.channel", "Channel", "string", "", search=_search_channels),
    Field("snd.mode", "Mode", "enum", 0, items=((0, "Loop", "while the channel is non-zero"),
                                               (1, "One-shot", "when the channel rises past the trigger"),
                                               (2, "While changing", "while the channel changes"))),
    Field("snd.trigger", "Trigger", show=lambda o: int(o.get("snd.mode", 0)) == 1),
    Field("snd.falloffM", "Falloff", unit="LENGTH", minimum=0.0, description="0: heard only in the aircraft"),
    # Key points
    Field("point.kind", "Kind", "enum", "Attach", items=POINT_KINDS),
    Field("point.role", "Role", "enum", "pilot", items=("pilot", "copilot", "passenger"),
          show=lambda o: o.get("point.kind") == "Seat"),
    Field("point.side", "Side", "enum", "L", items=(("L", "Left", ""), ("R", "Right", "")),
          show=lambda o: o.get("point.kind") in ("Grip", "Foot")),
    Field("point.seat", "Seat", "string", "", search=_search_seats,
          show=lambda o: o.get("point.kind") in ("Grip", "Foot"), description="the Seat point this limb belongs to"),
    Field("point.tags", "Tags", "string", "", description="free words, separated by commas"),
    # Widget plates
    Field("plate.widget", "Widget", "string", "", search=_search_widgets,
          description="the cockpit widget the app draws on the plate"),
    Field("plate.widthM", "Width", "float", PLATE_SIZE_M, "LENGTH", 0.005, description="the plate's width"),
    Field("plate.heightM", "Height", "float", PLATE_SIZE_M, "LENGTH", 0.005, description="the plate's height"),
    Field("plate.hides", "Hides", "string", "", search=_search_parts,
          description="the cockpit parts the widget replaces (the gauge's face and needles), separated by commas"),
)}


# Kinds ----------------------------------------------------------------------------------------------------------------

class Handle:
    """A length dragged in the viewport: the field, its label, the local axis it runs along, its minimum."""

    def __init__(self, key, label, along, minimum, colour, scale=1.0):
        """`scale`: where the arrow sits for a value, as a share of it (0.5 for a size centred on the origin)."""
        self.key, self.label, self.along, self.minimum, self.colour = key, label, Vector(along), minimum, colour
        self.scale = scale


class Kind:
    def __init__(self, id, label, prefix, toggle, fields, single=False, mesh=False, display="ARROWS", size=0.3,
                 presets=(), handles=(), icon="EMPTY_AXIS", axes=None):
        self.id, self.label, self.prefix, self.toggle, self.fields = id, label, prefix, toggle, fields
        self.single, self.mesh, self.display, self.size = single, mesh, display, size
        self.presets, self.handles, self.icon = presets, handles, icon
        self.axes = axes or (FORWARD, UP)  # a new object's local X and Z when its preset doesn't say

    def matches(self, obj) -> bool:
        if obj is None or (obj.type == "MESH") != self.mesh or (obj.type != "MESH" and obj.type != "EMPTY"):
            return False
        if self.single:
            return obj.name == self.prefix
        return obj.name.startswith(self.prefix + ".") and ".LOD" not in obj.name


def _f(*keys):
    return [FIELDS[k] for k in keys]


def _preset(name, x=FORWARD, z=UP, **props):
    return {"name": name, "x": Vector(x), "z": Vector(z), "props": props}


STRUT, TYRE = (1.0, 0.55, 0.1), (1.0, 0.85, 0.2)

KINDS = (
    Kind("mass", "Centre of Mass", "CenterOfMass", "show_mass", _f("fm.massKg", "fm.inertia"), single=True,
         display="PLAIN_AXES", icon="PIVOT_MEDIAN"),
    Kind("surface", "Surface", "Surface", "show_surfaces",
         _f("fm.incidenceDeg", "fm.dynamicPressureRatio", "fm.downwashRetained", "fm.sweepDeg",
            "fm.aspectRatioOverride", "fm.polar", *(k for k in FIELDS if k.startswith("fm.polar."))),
         presets=(_preset("Wing"), _preset("Stabilizer"), _preset("Fin", z=-PORT)), size=0.5, icon="MOD_SIMPLIFY"),
    Kind("panel", "Panel", "Panel", "show_surfaces",
         _f("fm.chordFraction", "fm.modulator", "fm.controlAlphaEffectiveness", "fm.fullScaleN"), mesh=True,
         icon="MESH_PLANE"),
    Kind("force", "Force", "Force", "show_forces", _f("fm.role", "fm.fullScaleN"),
         presets=(_preset("Weight", x=(0, 0, -1), z=FORWARD, **{"fm.role": "Weight"}),
                  _preset("Thrust", **{"fm.role": "Thrust"}),
                  _preset("Drag", x=-FORWARD, **{"fm.role": "Drag"})), size=0.6, icon="FORCE_FORCE"),
    Kind("gear", "Gear Leg", "Gear", "show_gear",
         _f("fm.tireRadiusM", "fm.travelM", "fm.staticSagM", "fm.dampingRatio", "fm.steer", "fm.maxSteerDeg",
            "fm.brakeChannel", "fm.maxBrakeForceN", "fm.frictionMu", "fm.rollingResistance"),
         display="SPHERE", size=0.2,
         presets=tuple(_preset(leg, **{"fm.steer": 1 if leg == "Nose" else 0,
                                       "fm.maxSteerDeg": 30.0 if leg == "Nose" else 0.0,
                                       "fm.brakeChannel": {"MainL": 0, "MainR": 1}.get(leg, -1)})
                       for leg in rig.LEGS),
         handles=(Handle("fm.travelM", "travel", (0, 0, 1), 0.0, STRUT),
                  Handle("fm.tireRadiusM", "tyre radius", (1, 0, 0), 0.01, TYRE)), icon="MESH_UVSPHERE"),
    Kind("strike", "Strike Shape", "Strike", "show_strikes", _f("fm.shape"), mesh=True,
         presets=tuple(_preset(p, **{"fm.shape": "capsule" if p == "Propeller" else "box"}) for p in STRIKE_PARTS),
         icon="MESH_CUBE"),
    Kind("light", "Light", "Light", "show_lights",
         _f("fm.kind", "fm.color", "fm.strength", "fm.blink", "fm.cycleSeconds", "fm.glowScale", "fm.glowSizeM",
            "fm.maxIntensity", "fm.innerConeDeg", "fm.outerConeDeg", "fm.attenuationM"), size=0.25,
         presets=(_preset("NavLeft", x=PORT, **{"fm.kind": "marker", "fm.color": [0.9, 0.1, 0.1]}),
                  _preset("NavRight", x=-PORT, **{"fm.kind": "marker", "fm.color": [0.1, 0.9, 0.1]}),
                  _preset("Tail", x=-FORWARD, **{"fm.kind": "marker", "fm.color": [0.95, 0.95, 0.95]}),
                  _preset("Beacon", x=UP, z=FORWARD, **{"fm.kind": "marker", "fm.color": [1.0, 0.0, 0.0],
                                                        "fm.blink": "beacon", "fm.cycleSeconds": 1.0}),
                  _preset("StrobeL", x=PORT, **{"fm.kind": "marker", "fm.blink": "strobe", "fm.cycleSeconds": 1.0}),
                  _preset("StrobeR", x=-PORT, **{"fm.kind": "marker", "fm.blink": "strobe", "fm.cycleSeconds": 1.0}),
                  _preset("Landing", **{"fm.kind": "spot", "fm.innerConeDeg": 12.0, "fm.outerConeDeg": 20.0,
                                        "fm.attenuationM": 300.0}),
                  _preset("Taxi", **{"fm.kind": "spot", "fm.innerConeDeg": 25.0, "fm.outerConeDeg": 40.0,
                                     "fm.attenuationM": 60.0})),
         handles=(Handle("fm.glowSizeM", "glow size", (0, 1, 0), 0.0, (1.0, 1.0, 0.6)),), icon="LIGHT_POINT"),
    Kind("propeller", "Propeller Disc", "PropellerDisc", "show_propeller",
         _f("fm.joint", "fm.radiusM", "fm.blurRpm"), single=True, display="CIRCLE", size=0.95,
         handles=(Handle("fm.radiusM", "radius", (1, 0, 0), 0.01, (0.8, 0.8, 1.0)),), icon="MESH_CIRCLE"),
    Kind("eye", "Eye Point", "EyePoint", "show_eye", [], single=True, icon="HIDE_OFF"),
    Kind("point", "Key Point", "Point", "show_points",
         _f("point.kind", "point.role", "point.side", "point.seat", "point.tags"), size=0.15,
         presets=(_preset("Pilot", **{"point.kind": "Seat", "point.role": "pilot"}),
                  _preset("Copilot", **{"point.kind": "Seat", "point.role": "copilot"}),
                  _preset("Passenger", **{"point.kind": "Seat", "point.role": "passenger"}),
                  *(_preset(f"Pilot{limb}{side}", **{"point.kind": kind, "point.side": side, "point.seat": "Pilot"})
                    for limb, kind in (("Hand", "Grip"), ("Foot", "Foot")) for side in "LR"),
                  _preset("Camera", **{"point.kind": "Camera"})), icon="EMPTY_ARROWS"),
    Kind("plate", "Widget Plate", "Plate", "show_plates",
         _f("plate.widget", "plate.widthM", "plate.heightM", "plate.hides"), display="PLAIN_AXES", size=0.02,
         presets=tuple(_preset(w, x=-PORT, z=UP, **{"plate.widget": w}) for w in WIDGETS),
         handles=(Handle("plate.widthM", "width", (1, 0, 0), 0.005, (0.5, 1.0, 0.9), scale=0.5),
                  Handle("plate.heightM", "height", (0, 0, 1), 0.005, (0.5, 1.0, 0.9), scale=0.5)),
         icon="MESH_PLANE", axes=(-PORT, UP)),
    Kind("sound", "Sound", "Sound", "show_sounds",
         _f("snd.source", "snd.channel", "snd.mode", "snd.trigger", "snd.falloffM"), display="PLAIN_AXES", size=0.2,
         handles=(Handle("snd.falloffM", "falloff", (1, 0, 0), 0.0, (0.7, 0.6, 1.0)),), icon="SPEAKER"),
)
BY_ID = {k.id: k for k in KINDS}
# A gear leg's fields when missing, as the add-on writes a new one
GEAR_DEFAULTS = {f.key[3:]: f.default for f in BY_ID["gear"].fields if f.key in (
    "fm.tireRadiusM", "fm.travelM", "fm.staticSagM", "fm.dampingRatio", "fm.steer", "fm.maxSteerDeg",
    "fm.brakeChannel")}


def in_physics(obj) -> bool:
    physics = bpy.data.collections.get("Physics")
    return obj is not None and physics is not None and obj.name in physics.all_objects


def kind_of(obj):
    """The kind of a Physics object, None for anything else."""
    if not in_physics(obj):
        return None
    for kind in KINDS:
        if kind.matches(obj):
            return kind
    return None


def physics_objects(kind_id=None, visible=True) -> list:
    """The Physics collection's objects of a kind (all kinds when None), visible ones only by default."""
    physics = bpy.data.collections.get("Physics")
    if physics is None:
        return []
    kinds = [BY_ID[kind_id]] if kind_id else KINDS
    return [o for o in physics.all_objects
            if any(k.matches(o) for k in kinds) and (not visible or o.visible_get())]


def get(obj, key):
    return FIELDS[key].read(obj)


def set_value(obj, key, value):
    FIELDS[key].write(obj, value)


# Typed Object properties -----------------------------------------------------------------------------------------------

def _owns(obj, field) -> bool:
    kind = kind_of(obj)
    return kind is not None and field in kind.fields


def _enum_items(field):
    out = []
    for i, item in enumerate(field.items):
        value, label, description = item if isinstance(item, tuple) else (item, item.capitalize(), "")
        out.append((str(value), label, description, i))
    return out


def _enum_values(field):
    return [item[0] if isinstance(item, tuple) else item for item in field.items]


def _make_prop(field):
    def owned(self):
        return _owns(self, field)

    if field.type == "enum":
        values = _enum_values(field)

        def get_(self):
            value = field.read(self) if owned(self) else field.default
            return values.index(value) if value in values else 0

        def set_(self, index):
            if owned(self):
                field.write(self, values[index])
        return EnumProperty(name=field.label, description=field.description, items=_enum_items(field),
                            get=get_, set=set_)

    def get_(self):
        if field.type in ("vector", "color"):
            return field.read(self) if owned(self) else tuple(field.default)
        value = field.read(self) if owned(self) else field.default
        return {"float": float, "int": int, "string": str}[field.type](value)

    def set_(self, value):
        if owned(self):
            field.write(self, value)

    common = {"name": field.label, "description": field.description, "get": get_, "set": set_}
    if field.type == "float":
        extra = {"unit": field.unit, "precision": 3 if field.unit != "MASS" else 1, "step": 1}
        if field.minimum is not None:
            extra["min"] = field.minimum
        if field.maximum is not None:
            extra["max"] = field.maximum
        return FloatProperty(**common, **extra)
    if field.type == "int":
        return IntProperty(**common, min=field.minimum if field.minimum is not None else -2 ** 31,
                           max=field.maximum if field.maximum is not None else 2 ** 31 - 1)
    if field.type == "vector":
        return FloatVectorProperty(**common, size=3)
    if field.type == "color":
        return FloatVectorProperty(**common, size=3, subtype="COLOR", min=0.0, soft_max=1.0)
    return StringProperty(**common, search=field.search) if field.search else StringProperty(**common)


# Add > Aircraft Pack ---------------------------------------------------------------------------------------------------

class AddError(ValueError):
    pass


def add_object(context, kind_id, name="", surface=None):
    """A new object of the kind in Physics at the 3D cursor, named after the preset or `name`, with the preset's axes
    and fields and the kind's defaults for the rest. A panel goes under `surface` (the active one when None), in its
    axes. Refuses a name already used."""
    kind = BY_ID[kind_id]
    preset = next((p for p in kind.presets if p["name"] == name), None)
    full = kind.prefix if kind.single else f"{kind.prefix}.{name}"
    if not kind.single and not name:
        raise AddError(f"a {kind.label.lower()} needs a name")
    if full in bpy.data.objects:
        raise AddError(f"{full} exists already")
    at = context.scene.cursor.location.copy()
    parent = None
    if kind.id == "panel":
        parent = surface or context.active_object
        if not BY_ID["surface"].matches(parent):
            raise AddError("a panel goes under a surface: make one active first")
        matrix = parent.matrix_world.normalized().to_3x3().to_4x4()
        matrix.translation = at
    else:
        matrix = layout.frame(preset["x"] if preset else kind.axes[0], preset["z"] if preset else kind.axes[1], at)
    physics = layout.ensure_collections(context.scene)["Physics"]
    if kind.mesh:
        half = (0.5, 1.0, 0.02) if kind.id == "panel" else (0.3, 0.3, 0.3)
        record = layout.box(half)
        data = bpy.data.meshes.new(full)
        data.from_pydata(record["vertices"], [], record["faces"])
        obj = bpy.data.objects.new(full, data)
        obj.display_type = "WIRE"
        obj.hide_render = True
    else:
        obj = bpy.data.objects.new(full, None)
        obj.empty_display_type = kind.display
        obj.empty_display_size = kind.size
    physics.objects.link(obj)
    obj.matrix_world = matrix
    if parent is not None:
        obj.parent = parent
        obj.matrix_parent_inverse = parent.matrix_world.inverted()
    for field in kind.fields:
        if field.show is None:
            field.write(obj, field.default)
    for key, value in (preset or {}).get("props", {}).items():
        FIELDS[key].write(obj, value)
    for field in kind.fields:  # the conditional fields, once the preset has decided which show
        if field.key not in obj and field.show(obj):
            field.write(obj, field.default)
    for o in context.selected_objects:
        o.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj
    return obj


class ACPACK_OT_add_physics(bpy.types.Operator):
    """Add a Physics object at the 3D cursor"""
    bl_idname = "acpack.add_physics"
    bl_label = "Add Physics Object"
    bl_options = {"REGISTER", "UNDO"}

    kind: EnumProperty(name="Kind", items=[(k.id, k.label, "") for k in KINDS])
    name: StringProperty(name="Name", description="the name after the kind's prefix (Gear.<Name>…)")

    @classmethod
    def description(cls, context, properties):
        kind = BY_ID[properties.kind]
        return f"Add {kind.label.lower()} {properties.name} to Physics at the 3D cursor".replace("  ", " ")

    def invoke(self, context, event):
        kind = BY_ID[self.kind]
        if not kind.single and not self.name:
            return context.window_manager.invoke_props_dialog(self)
        return self.execute(context)

    def execute(self, context):
        try:
            add_object(context, self.kind, self.name)
        except AddError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        return {"FINISHED"}


class ACPACK_MT_add_kind(bpy.types.Menu):
    """One kind's presets, and Other… for a name of one's own"""
    bl_idname = "ACPACK_MT_add_kind"
    bl_label = "Kind"

    def draw(self, context):
        kind = BY_ID[getattr(context, "acpack_kind", "gear")]
        for preset in kind.presets:
            op = self.layout.operator(ACPACK_OT_add_physics.bl_idname, text=preset["name"])
            op.kind, op.name = kind.id, preset["name"]
        self.layout.separator()
        op = self.layout.operator(ACPACK_OT_add_physics.bl_idname, text="Other…")
        op.kind, op.name = kind.id, ""


class ACPACK_MT_add(bpy.types.Menu):
    bl_idname = "ACPACK_MT_add"
    bl_label = "Aircraft Pack"

    def draw(self, context):
        for kind in KINDS:
            if kind.presets:
                row = self.layout.row()
                row.context_string_set("acpack_kind", kind.id)
                row.menu(ACPACK_MT_add_kind.bl_idname, text=kind.label, icon=kind.icon)
            else:
                op = self.layout.operator(ACPACK_OT_add_physics.bl_idname, text=kind.label, icon=kind.icon)
                op.kind, op.name = kind.id, ""


def _add_menu(self, context):
    self.layout.menu(ACPACK_MT_add.bl_idname, icon="OUTLINER_OB_EMPTY")


CLASSES = (ACPACK_OT_add_physics, ACPACK_MT_add_kind, ACPACK_MT_add)


def register():
    for field in FIELDS.values():
        setattr(bpy.types.Object, field.prop, _make_prop(field))
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.VIEW3D_MT_add.append(_add_menu)


def unregister():
    bpy.types.VIEW3D_MT_add.remove(_add_menu)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    for field in FIELDS.values():
        delattr(bpy.types.Object, field.prop)
