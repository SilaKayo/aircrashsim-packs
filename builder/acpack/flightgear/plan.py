# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The scene plan: everything the prepared Blender scene (blender-scene.md) holds, as JSON, in Blender's frame.

builder/blender/build_scene.py turns a plan into a .blend; nothing else runs inside Blender. A plan lists
materials, then objects in parent-first order. Each object has a name, a collection, a parent, its world matrix
(4x4 rows), custom properties, and either mesh data (vertices in the object's local frame) or an empty display.
"""

import math

from .model import fg_to_blender, mat_point

FORMAT_VERSION = 1
G = 9.80665


def _blender_matrix(x_axis, z_hint, origin):
    """Rows of a world matrix whose local X is `x_axis` (Blender frame); Z leans on `z_hint`; right-handed."""
    x = _unit(x_axis)
    y = _cross(z_hint, x)
    if math.sqrt(sum(c * c for c in y)) < 1e-6:
        y = _cross((1.0, 0.0, 0.0) if abs(x[0]) < 0.9 else (0.0, 1.0, 0.0), x)
    y = _unit(y)
    z = _cross(x, y)
    return [[x[0], y[0], z[0], origin[0]], [x[1], y[1], z[1], origin[1]], [x[2], y[2], z[2], origin[2]],
            [0.0, 0.0, 0.0, 1.0]]


def _unit(v):
    length = math.sqrt(sum(c * c for c in v))
    return tuple(c / length for c in v)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _apply(m, p):
    return tuple(m[i][0] * p[0] + m[i][1] * p[1] + m[i][2] * p[2] + m[i][3] for i in range(3))


UP = (0.0, 0.0, 1.0)
FORWARD = (0.0, -1.0, 0.0)  # the nose points towards -Y

# A symmetric section's analytic polar (formats.md §4.1), the starting point for a stabilizer or a fin: the 2D lift
# slope of thin-aerofoil theory, which the flight model reduces for the surface's aspect ratio.
TAIL_POLAR = {"liftSlopePerDeg": 0.11, "zeroLiftAlphaDeg": 0.0, "stallAlphaDeg": 16.0, "postStallLiftFraction": 0.5,
              "postStallWidthDeg": 12.0, "profileCd": 0.01, "postStallCd": 1.2, "oswald": 0.8, "cm0": 0.0}
IDENTITY = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]


def _r(values, digits=6):
    return [round(v, digits) for v in values]


class PlanBuilder:
    """`license`: the license tagged (src.license) on every object, unless its record says otherwise; `license_of`
    maps an upstream file (relative path) to its own license."""

    def __init__(self, license="", license_of=None):
        self.license = license
        self.license_of = license_of or (lambda _path: license)
        self.objects = []
        self.materials = []
        self._material_keys = {}
        self._names = set()
        self.joint_names = {}  # id(model item) -> its object's name, which unique() may have suffixed

    def unique(self, name: str) -> str:
        """The name, suffixed .1, .2... when taken; names that differ only in case are taken too, as the app's
        engine looks names up without regard to case."""
        name = (name or "part")[:60]
        candidate, n = name, 1
        while candidate.lower() in self._names:
            candidate = f"{name[:56]}.{n}"
            n += 1
        self._names.add(candidate.lower())
        return candidate

    def add(self, name, collection, matrix, props=None, parent=None, mesh=None, display="PLAIN_AXES", size=0.2,
            hidden=False):
        props = dict(props or {})
        if self.license:
            props.setdefault("src.license", self.license)
        record = {"name": self.unique(name), "collection": collection, "parent": parent,
                  "matrix": [_r(row) for row in matrix], "props": props, "hidden": hidden}
        if mesh is not None:
            record["mesh"] = mesh
        else:
            record["display"], record["size"] = display, round(size, 6)
        self.objects.append(record)
        return record["name"]

    def material(self, ac_material, texture: str, two_sided: bool, license="") -> int:
        key = (ac_material.name, ac_material.rgb, ac_material.trans, texture, two_sided)
        if key not in self._material_keys:
            stem = texture.rsplit("/", 1)[-1].rsplit(".", 1)[0] if texture else "flat"
            self._material_keys[key] = len(self.materials)
            self.materials.append({
                "name": f"{stem}.{ac_material.name}"[:60],
                "color": list(ac_material.rgb) + [round(1.0 - ac_material.trans, 4)],
                "emission": list(ac_material.emis),
                "roughness": round(1.0 - min(ac_material.shi, 128.0) / 128.0, 4),
                "image": texture,
                "imageLicense": license or self.license,
                "twoSided": two_sided,
            })
        return self._material_keys[key]


def _mesh_record(builder: PlanBuilder, item, textures: dict, texture_licenses: dict):
    """Faces of an imported mesh in Blender world coordinates; None if it has no polygon."""
    mesh = item.mesh
    vertices = [_r(fg_to_blender(mat_point(item.matrix, v))) for v in mesh.vertices]
    faces, uvs, materials, smooth = [], [], [], []
    texture = textures.get(str(item.texture_path)) if item.texture_path else None
    texture_license = texture_licenses.get(str(item.texture_path), "") if item.texture_path else ""
    su, sv = mesh.texrep
    ou, ov = mesh.texoff
    for surface in mesh.surfaces:
        if surface.kind != 0 or len(surface.refs) < 3:
            continue
        faces.append([index for index, _u, _v in surface.refs])
        uvs.extend([round(u * su + ou, 6), round(v * sv + ov, 6)] for _i, u, v in surface.refs)
        materials.append(builder.material(item.materials[surface.material], texture, surface.two_sided,
                                          texture_license))
        smooth.append(surface.smooth)
    if not faces:
        return None
    return {"vertices": vertices, "faces": faces, "uvs": uvs, "materials": materials, "smooth": smooth,
            "creaseDeg": mesh.crease}


def add_model(builder: PlanBuilder, root, textures: dict, gear_names: dict, texture_licenses=None) -> dict:
    """The imported parts and joints. Returns {item id: object name} for joints."""
    joint_names = {}
    counts = {"meshes": 0, "reference": 0, "joints": 0}

    def has_visible_mesh(item):
        return any(m.kind == "mesh" and m.visible() for m in item.walk())

    def visit(item, parent_joint, hidden):
        hidden = hidden or item.hidden
        if item.kind == "joint" and not hidden and has_visible_mesh(item):
            joint = item.joint
            channel = joint["channel"]
            if channel.startswith("gear.") and channel.rsplit(".", 1)[-1].isdigit():
                index = int(channel.rsplit(".", 1)[-1])
                channel = f"{channel.rsplit('.', 1)[0]}.{gear_names.get(index, index)}"
            pivot = fg_to_blender(joint["pivot"])
            axis = fg_to_blender(joint["axis"])
            matrix = _blender_matrix(axis, UP if abs(axis[2]) < 0.9 else FORWARD, pivot)
            visible_meshes = [m for m in item.walk() if m.kind == "mesh" and m.visible()]
            collection = "Cockpit" if all(m.cockpit for m in visible_meshes) else "Exterior"
            props = {"rig.kind": joint["kind"], "rig.channel": channel, "rig.map": [x for pair in joint["map"]
                                                                                   for x in pair],
                     "fg.property": joint["property"] or ", ".join(joint["expression"]), "fg.file": joint["file"]}
            name = builder.add(item.name, collection, matrix, props, parent=parent_joint, display="ARROWS",
                               size=0.15)
            joint_names[id(item)] = builder.joint_names[id(item)] = name
            counts["joints"] += 1
            parent_joint = name
        elif item.kind == "mesh":
            record = _mesh_record(builder, item, textures, texture_licenses or {})
            if record is not None:
                if hidden:
                    builder.add(item.name, "Reference", IDENTITY, {"fg.file": item.source, "fg.hidden": item.reason
                                                                   or _hidden_reason(item),
                                                                   "src.license": builder.license_of(item.source)},
                                mesh=record, hidden=True)
                    counts["reference"] += 1
                else:
                    builder.add(item.name, "Cockpit" if item.cockpit else "Exterior", IDENTITY,
                                {"fg.file": item.source, "src.license": builder.license_of(item.source)},
                                parent=parent_joint, mesh=record)
                    counts["meshes"] += 1
        for child in item.children:
            visit(child, parent_joint, hidden)

    visit(root, None, False)
    return counts


def _hidden_reason(item):
    node = item
    while node is not None:
        if node.hidden:
            return node.reason or "hidden"
        node = node.parent
    return "hidden"


def _box(half):
    hx, hy, hz = half
    vertices = [(sx * hx, sy * hy, sz * hz) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
    faces = [[0, 1, 3, 2], [4, 6, 7, 5], [0, 4, 5, 1], [2, 3, 7, 6], [0, 2, 6, 4], [1, 5, 7, 3]]
    return {"vertices": [_r(v) for v in vertices], "faces": faces, "uvs": [], "materials": [], "smooth": [],
            "creaseDeg": 30.0}


def add_layout(builder: PlanBuilder, layout: dict, sounds: list):
    mass = layout["centerOfMass"]
    builder.add("CenterOfMass", "Physics", _blender_matrix(FORWARD, UP, fg_to_blender(mass["position"])),
                {"fm.massKg": round(mass["massKg"], 3), "fm.inertia": _r(mass["inertia"], 3)}, size=0.3)

    for surface in layout["surfaces"]:
        origin = fg_to_blender(surface["position"])
        # The fin is rolled so +Z points to starboard (-X in Blender): local Y up the span.
        matrix = _blender_matrix(FORWARD, (-1.0, 0.0, 0.0) if surface["fin"] else UP, origin)
        wing = surface["name"] == "Wing"
        props = {"fm.incidenceDeg": 0.0, "fm.dynamicPressureRatio": 1.0 if wing else 0.9,
                 "fm.downwashRetained": 1.0 if wing else 0.5, "fm.sweepDeg": 0.0, "fm.aspectRatioOverride": 0.0,
                 "fm.polar": "wing" if wing else "analytic", "fm.areaM2": round(surface.get("areaM2") or 0.0, 4)}
        if not wing:
            props.update({f"fm.polar.{name}": value for name, value in TAIL_POLAR.items()})
        surface_name = builder.add(f"Surface.{surface['name']}", "Physics", matrix, props, display="ARROWS", size=0.5)
        for panel in surface["panels"]:
            centre = fg_to_blender(tuple(surface["position"][i] + panel["centre"][i] for i in range(3)))
            panel_matrix = [row[:3] + [centre[i]] if i < 3 else row for i, row in enumerate(matrix)]
            half = (panel["chordM"] / 2, panel["spanM"] / 2, 0.02)
            builder.add(f"Panel.{panel['name']}", "Physics", panel_matrix, {
                "fm.chordFraction": panel["chordFraction"], "fm.modulator": panel["modulator"],
                "fm.controlAlphaEffectiveness": 0.5, "fm.fullScaleN": round(mass["massKg"] * G * 0.5, 1)},
                parent=surface_name, mesh=_box(half))

    for force in layout["forces"]:
        builder.add(f"Force.{force['name']}", "Physics",
                    _blender_matrix(fg_to_blender(force["direction"]), UP if force["role"] != "Weight" else FORWARD,
                                    fg_to_blender(force["position"])),
                    {"fm.role": force["role"], "fm.fullScaleN": round(force["fullScaleN"], 1)},
                    display="ARROWS", size=0.6)

    for leg in layout["gear"]:
        builder.add(f"Gear.{leg['name']}", "Physics", _blender_matrix(FORWARD, UP, fg_to_blender(leg["wheelCenter"])), {
            "fm.tireRadiusM": round(leg["tireRadiusM"], 4), "fm.travelM": round(leg["travelM"], 4),
            "fm.staticSagM": round(leg["staticSagM"], 4), "fm.dampingRatio": round(leg["dampingRatio"], 3),
            "fm.steer": leg["steer"], "fm.maxSteerDeg": leg["maxSteerDeg"], "fm.brakeChannel": leg["brakeChannel"],
            "fm.frictionMu": leg["frictionMu"], "fm.rollingResistance": leg["rollingResistance"],
            "fg.contact": leg["contact"]["name"]}, display="SPHERE", size=leg["tireRadiusM"])

    for light in layout["lights"]:
        props = {"fm.kind": light["kind"], "fm.color": _r(light["color"], 4), "fm.strength": 1.0,
                 "fm.blink": light["blink"], "fm.cycleSeconds": light["cycleSeconds"], "fg.file": light["file"]}
        if light["kind"] == "spot":
            props.update({"fm.outerConeDeg": light["outerConeDeg"], "fm.innerConeDeg": round(light["outerConeDeg"] * 0.6, 2),
                          "fm.attenuationM": light["attenuationM"], "fm.maxIntensity": 1.0})
        else:
            props.update({"fm.glowScale": 1.0, "fm.glowSizeM": 0.15})
        builder.add(f"Light.{light['name']}", "Physics",
                    _blender_matrix(fg_to_blender(light["direction"]), UP, fg_to_blender(light["position"])), props,
                    display="ARROWS", size=0.25)

    propeller = layout.get("propeller")
    if propeller:
        # Blender draws a circle empty in its local XZ plane: the scene's own axes put the disc across the shaft.
        builder.add("PropellerDisc", "Physics",
                    _blender_matrix((1.0, 0.0, 0.0), UP, fg_to_blender(propeller["position"])),
                    {"fm.joint": builder.joint_names.get(id(propeller.get("jointItem")), propeller["joint"]),
                     "fm.blurRpm": propeller["blurRpm"], "fm.radiusM": round(propeller["radiusM"], 4)},
                    display="CIRCLE", size=propeller["radiusM"])

    eye = layout["eyePoint"]
    builder.add("EyePoint", "Physics", _blender_matrix(FORWARD, UP, fg_to_blender(eye["position"])), {},
                display="ARROWS", size=0.3)

    for seat in layout.get("seats", []):
        builder.add(f"Point.{seat['name']}", "Physics", _blender_matrix(FORWARD, UP, fg_to_blender(seat["position"])),
                    {"point.kind": "Seat", "point.role": seat["role"], "fg.model": seat["path"]},
                    display="ARROWS", size=0.15)

    for sound in sounds:
        position = fg_to_blender(sound["position"]) if sound["position"] else (0.0, 0.0, 0.0)
        builder.add(f"Sound.{sound['name']}", "Physics", _blender_matrix(FORWARD, UP, position), {
            "snd.source": sound["source"], "snd.channel": sound["channel"], "snd.mode": sound["mode"],
            "snd.trigger": sound["trigger"], "snd.pitch": [x for pair in sound["pitch"] for x in pair],
            "snd.volume": [x for pair in sound["volume"] for x in pair], "snd.falloffM": sound["falloffM"],
            "fg.sound": sound["fgName"]}, display="PLAIN_AXES", size=0.2)

    for contact in layout["structureContacts"]:
        builder.add(f"Contact.{contact['name']}", "Reference",
                    _blender_matrix(FORWARD, UP, fg_to_blender(contact["position"])),
                    {"fg.contact": contact["name"], "fg.note": "JSBSim structure contact: a hint for a strike shape"},
                    display="PLAIN_AXES", size=0.1)


def params_from(layout: dict, root, jsb: dict) -> dict:
    """fm.params.json: what the import can read; the rest is tuned by hand against the type's handbook."""
    params = {}
    metrics = jsb["metrics"]
    if metrics.get("wingAreaM2"):
        params["wing.areaM2"] = round(metrics["wingAreaM2"], 4)
    if metrics.get("chordM"):
        params["wing.meanChordM"] = round(metrics["chordM"], 4)
    travel = {}
    for item in root.walk():
        if item.kind == "joint" and item.joint["kind"] == "rotate" and item.joint["channel"].startswith("surface."):
            if any(m.visible() for m in item.walk() if m.kind == "mesh"):
                peak = max(abs(y) for _x, y in item.joint["map"])
                key = item.joint["channel"].split(".", 1)[1]
                travel[key] = max(travel.get(key, 0.0), peak)
    for key, name in (("aileronL", "aileron"), ("aileronR", "aileron"), ("elevator", "elevator"),
                      ("rudder", "rudder")):
        if key in travel:
            params[f"control.{name}.maxDeg"] = max(params.get(f"control.{name}.maxDeg", 0.0), travel[key])
    if "flaps" in travel:
        params["flaps.maxDeg"] = travel["flaps"]
    return params
