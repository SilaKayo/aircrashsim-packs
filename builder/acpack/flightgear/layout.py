# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The flight-model layout pre-placed from a FlightGear aircraft: the Physics collection's objects
(blender-scene.md §4) in FlightGear's aircraft frame, measured where the FDM is silent.

Everything here is a starting point. Where a number is estimated rather than read, the layout's `notes` say so,
and the numbers are then tuned by hand against the type's handbook.
"""

import fnmatch
import math
import re

G = 9.80665

DEFAULT_LEGS = {"left": "MainL", "right": "MainR", "nose": "Nose", "tail": "Tail"}


def _bounds(points):
    return tuple(min(p[i] for p in points) for i in range(3)), tuple(max(p[i] for p in points) for i in range(3))


def _meshes(root, patterns):
    return [m for m in root.walk() if m.kind == "mesh" and m.visible()
            and any(fnmatch.fnmatch(m.name, p) for p in patterns)]


def _points(meshes):
    return [p for m in meshes for p in m.world_vertices()]


def _leg_name(contact, centre_x):
    x, y, _z = contact["position"]
    if y < -0.3:
        return "MainL"
    if y > 0.3:
        return "MainR"
    return "Nose" if x < centre_x else "Tail"


def build_layout(model, jsb: dict, config: dict) -> dict:
    """`model`: a loaded FlightGearModel. `jsb`: Jsbsim.read(). `config`: the pack's import config."""
    notes = []
    root = model.root
    metrics = jsb["metrics"]
    layout = {"notes": notes}

    # Mass ----------------------------------------------------------------------------------------------------------
    mass = jsb.get("mass") or {}
    parts = [(mass.get("emptyKg") or 0.0, mass.get("emptyCenter") or (0.0, 0.0, 0.0))]
    parts += [(p["massKg"], p["position"]) for p in mass.get("pointmasses", []) if p["position"]]
    parts += [(t["contentsKg"], t["position"]) for t in jsb.get("tanks", []) if t["position"]]
    loaded = sum(m for m, _ in parts)
    centre = tuple(sum(m * p[i] for m, p in parts) / loaded for i in range(3)) if loaded else (0.0, 0.0, 0.0)
    mass_kg = config.get("massKg") or loaded
    if config.get("massKg"):
        notes.append(f"mass {mass_kg:.1f} kg from the import config (JSBSim's loading: {loaded:.1f} kg)")
    else:
        notes.append(f"mass {mass_kg:.1f} kg: JSBSim's empty weight, point masses and tank contents")
    scale = mass_kg / (mass.get("emptyKg") or mass_kg)
    inertia = tuple(i * scale for i in mass.get("inertiaEmpty", (0.0, 0.0, 0.0)))
    notes.append(f"inertia: JSBSim's empty inertia scaled by {scale:.3f} to that mass")
    layout["centerOfMass"] = {"position": centre, "massKg": mass_kg, "inertia": inertia}

    # Gear legs -----------------------------------------------------------------------------------------------------
    excluded = config.get("contactsExclude", [])
    names = config.get("legs", {})
    bogeys = [c for c in jsb["contacts"] if c["type"] == "BOGEY"
              and not any(fnmatch.fnmatch(c["name"], p) for p in excluded)]
    wheel_meshes = _meshes(root, config.get("wheelMeshes", ["*Wheel*", "*wheel*"]))
    legs = []
    for contact in bogeys:
        name = names.get(contact["name"]) or _leg_name(contact, centre[0])
        cx, cy, _cz = contact["position"]
        radius, wheel = None, None
        best = None
        for mesh in wheel_meshes:
            low, high = _bounds(mesh.world_vertices())
            mid = ((low[0] + high[0]) / 2, (low[1] + high[1]) / 2)
            distance = math.hypot(mid[0] - cx, mid[1] - cy)
            if best is None or distance < best:
                best, radius, wheel = distance, (high[2] - low[2]) / 2, mesh.name
        if radius is None or best > 0.5:
            radius = 0.2
            notes.append(f"gear {name}: no wheel mesh near the contact, tyre radius {radius} m assumed")
        else:
            notes.append(f"gear {name}: tyre radius {radius:.3f} m from mesh {wheel}")
        legs.append({"name": name, "contact": contact, "tireRadiusM": radius,
                     "wheelCenter": (cx, cy, contact["position"][2] + radius)})

    # Static load per leg by the lever rule along x: the nose or tail leg against the mains.
    mains = [leg for leg in legs if leg["name"].startswith("Main")]
    others = [leg for leg in legs if not leg["name"].startswith("Main")]
    loads = {}
    if mains and len(others) == 1:
        x_main = sum(leg["contact"]["position"][0] for leg in mains) / len(mains)
        x_other = others[0]["contact"]["position"][0]
        share = (x_main - centre[0]) / (x_main - x_other) if x_main != x_other else 0.0
        loads[others[0]["name"]] = mass_kg * share
        for leg in mains:
            loads[leg["name"]] = mass_kg * (1 - share) / len(mains)
    else:
        for leg in legs:
            loads[leg["name"]] = mass_kg / max(len(legs), 1)
        notes.append("gear loads shared equally: not a single nose or tail leg with mains")
    brakes = {"LEFT": 0, "RIGHT": 1, "CENTER": 0, "NOSE": -1, "TAIL": -1, "NONE": -1}
    for leg in legs:
        contact = leg["contact"]
        k = contact["springNPerM"]
        leg_mass = loads.get(leg["name"], 0.0)
        sag = leg_mass * G / k if k else 0.05
        travel = min(max(4.0 * sag, 0.08), 0.4)
        damping = contact["dampingNsPerM"] / (2 * math.sqrt(k * leg_mass)) if k and leg_mass else 0.5
        leg.update({
            "staticLoadKg": leg_mass, "staticSagM": sag, "travelM": travel, "dampingRatio": damping,
            "frictionMu": contact["staticFriction"], "rollingResistance": contact["rollingFriction"],
            "steer": 2 if contact["maxSteerDeg"] >= 360 else (1 if contact["maxSteerDeg"] > 0 else 0),
            "maxSteerDeg": contact["maxSteerDeg"] if contact["maxSteerDeg"] < 360 else 0.0,
            "brakeChannel": brakes.get(contact["brakeGroup"], -1),
        })
        notes.append(f"gear {leg['name']}: static sag {sag:.3f} m from JSBSim's spring at {leg_mass:.0f} kg;"
                     f" travel {travel:.3f} m estimated (4 x sag)")
    layout["gear"] = legs
    layout["gearNames"] = {contact["index"]: leg["name"] for leg in legs for contact in [leg["contact"]]}

    # Structure contacts are hints for strike shapes, kept in Reference.
    layout["structureContacts"] = [c for c in jsb["contacts"] if c["type"] == "STRUCTURE"
                                   and not any(fnmatch.fnmatch(c["name"], p) for p in excluded)]

    # Engine, propeller, forces -------------------------------------------------------------------------------------
    engine_index = config.get("engine", 0)
    engines = jsb.get("engines", [])
    forward = (-1.0, 0.0, 0.0)  # x is aft
    if engines:
        thruster = engines[engine_index].get("thruster") or {}
        hub = thruster.get("position") or (0.0, 0.0, 0.0)
        spinner = [j for j in root.walk() if j.kind == "joint" and j.joint["channel"] == "engine.propellerRpm"
                   and any(m.visible() for m in j.walk() if m.kind == "mesh")]
        layout["propeller"] = {"position": hub, "direction": forward,
                               "radiusM": (thruster.get("diameterM") or 0.0) / 2,
                               "joint": spinner[0].name if spinner else "", "jointItem": spinner[0] if spinner else None,
                               "blurRpm": config.get("propellerBlurRpm", 1000.0),
                               "engineFile": engines[engine_index]["file"], "thrusterFile": thruster.get("file", "")}
        if not spinner:
            notes.append("propeller: no visible joint on engine.propellerRpm")
    else:
        hub = None
    forces = [{"name": "Weight", "role": "Weight", "position": centre, "direction": (0.0, 0.0, -1.0),
               "fullScaleN": mass_kg * G}]
    if hub is not None:
        forces.append({"name": "Thrust", "role": "Thrust", "position": hub, "direction": forward,
                       "fullScaleN": mass_kg * G * 0.3})
    if metrics.get("aeroReference"):
        forces.append({"name": "Drag", "role": "Drag", "position": metrics["aeroReference"],
                       "direction": (1.0, 0.0, 0.0), "fullScaleN": mass_kg * G * 0.3})
    layout["forces"] = forces

    # Eye point: FlightGear's first view (the pilot's seat); its offsets are x right, y up, z aft.
    view = model.state.find("sim/view") if model.state is not None else None
    if view is not None and view.find("config/x-offset-m") is not None:
        eye = (view.number("config/z-offset-m"), view.number("config/x-offset-m"), view.number("config/y-offset-m"))
        notes.append("eye point: FlightGear's view 0 (the pilot's seat)")
    else:
        eye = metrics.get("eyePoint") or (0.0, 0.0, 0.0)
        notes.append("eye point: JSBSim's EYEPOINT")
    layout["eyePoint"] = {"position": eye, "direction": forward}

    # Seats: where the model places its pilot, copilot and passengers, seeds for the key points (Seat)
    seats, taken = [], set()
    for occupant in getattr(model, "occupants", []):
        name = re.sub(r"[^A-Za-z0-9_]", "", occupant["name"].title() if occupant["name"].islower() else occupant["name"])
        if not name or name in taken:
            continue
        taken.add(name)
        lowered = occupant["name"].lower().replace("-", "")
        role = "copilot" if "copilot" in lowered else "pilot" if "pilot" in lowered else "passenger"
        seats.append({"name": name, "role": role, "position": occupant["position"], "path": occupant["path"]})
    layout["seats"] = seats
    if seats:
        notes.append(f"seats: {', '.join(s['name'] for s in seats)} from the model's occupants")

    # Lights ----------------------------------------------------------------------------------------------------
    lights = []
    lights_excluded = config.get("lightsExclude", [])
    for item in root.walk():
        if item.kind != "light" or any(fnmatch.fnmatch(item.name, p) for p in lights_excluded):
            continue
        data = item.joint
        name = item.name
        lowered = name.lower()
        blink = "strobe" if "strobe" in lowered else ("beacon" if "beacon" in lowered else "")
        # FlightGear draws nav and tail lights as wide spots; ours are markers. A real beam is narrower.
        spot = data["type"] == "spot" and not blink and 0 < data["cutoffDeg"] < 85
        lights.append({"name": name, "kind": "spot" if spot else "marker", "position": data["position"],
                       "direction": data["direction"] or forward, "color": data["colour"], "blink": blink,
                       "cycleSeconds": 1.0 if blink else 0.0, "attenuationM": data["rangeM"],
                       "outerConeDeg": data["cutoffDeg"], "file": data["file"]})
    layout["lights"] = lights

    # Aerofoil surfaces -------------------------------------------------------------------------------------------
    chord = metrics.get("chordM") or 1.0
    span = metrics.get("wingSpanM") or 10.0
    reference = metrics.get("aeroReference") or (0.0, 0.0, 0.0)
    surfaces = []

    def joint_meshes(channel):
        return [m for j in root.walk() if j.kind == "joint" and j.joint["channel"] == channel
                for m in j.walk() if m.kind == "mesh" and m.visible()]

    wing_points = _points(joint_meshes("surface.aileronL") + joint_meshes("surface.aileronR")
                          + joint_meshes("surface.flaps"))
    wing_z = (sum(p[2] for p in wing_points) / len(wing_points)) if wing_points else reference[2]
    root_y = config.get("wingRootM")
    flap_points = _points(joint_meshes("surface.flaps"))
    if root_y is None and flap_points:
        root_y = min(abs(p[1]) for p in flap_points)
        root_note = "the flaps' inboard edge"
    elif root_y is None:
        root_y, root_note = 0.6, "assumed"
    else:
        root_note = "the import config"
    panels = []
    for side, sign, channel in (("L", -1, "surface.aileronL"), ("R", 1, "surface.aileronR")):
        aileron = _points(joint_meshes(channel))
        inboard = min(abs(p[1]) for p in aileron) if aileron else root_y + (span / 2 - root_y) * 0.55
        if not aileron:
            notes.append(f"wing {side}: no aileron mesh, aileron inboard edge assumed at 55 % of the half span")
        tip = span / 2
        for name, y0, y1, modulator in ((f"WingInner{side}", root_y, inboard, "surface.flaps"),
                                        (f"WingOuter{side}", inboard, tip, channel)):
            panels.append({"name": name, "centre": (0.0, sign * (y0 + y1) / 2, 0.0), "spanM": y1 - y0,
                           "chordM": chord, "modulator": modulator, "chordFraction": 0.25})
    surfaces.append({"name": "Wing", "position": (reference[0], 0.0, wing_z), "fin": False, "panels": panels,
                     "areaM2": metrics.get("wingAreaM2")})
    notes.append(f"wing: at JSBSim's AERORP, at the control surfaces' mean height; root {root_y:.2f} m from"
                 f" {root_note}; inner panels to the ailerons' inboard edge")

    for name, channel, area_key, fin in (("Stabilizer", "surface.elevator", "htailAreaM2", False),
                                         ("Fin", "surface.rudder", "vtailAreaM2", True)):
        patterns = config.get("surfaceMeshes", {}).get(name)
        meshes = _meshes(root, patterns) if patterns else []
        meshes += joint_meshes(channel)
        points = _points(meshes)
        if not points:
            notes.append(f"{name}: no meshes, not placed")
            continue
        low, high = _bounds(points)
        area = metrics.get(area_key) or 1.0
        if fin:
            height = high[2] - low[2]
            surface_chord = area / height if height else chord
            position = (high[0] - 0.75 * surface_chord, 0.0, (low[2] + high[2]) / 2)
            panel_list = [{"name": "Fin", "centre": (0.0, 0.0, 0.0), "spanM": height, "chordM": surface_chord,
                           "modulator": channel, "chordFraction": 0.25}]
        else:
            width = high[1] - low[1]
            surface_chord = area / width if width else chord
            position = (high[0] - 0.75 * surface_chord, 0.0, (low[2] + high[2]) / 2)
            panel_list = [{"name": f"Stabilizer{side}", "centre": (0.0, sign * width / 4, 0.0), "spanM": width / 2,
                           "chordM": surface_chord, "modulator": channel, "chordFraction": 0.25}
                          for side, sign in (("L", -1), ("R", 1))]
        surfaces.append({"name": name, "position": position, "fin": fin, "panels": panel_list, "areaM2": area})
        # From the trailing edge (the rudder's or elevator's, x aft here): a fin's mesh often runs forward into a
        # dorsal fin, so its leading edge says little about where the surface's lift acts
        notes.append(f"{name}: from the bounds of its meshes; chord = JSBSim area / span; quarter chord 0.75 chord"
                     f" ahead of the trailing edge")
    layout["surfaces"] = surfaces
    return layout
