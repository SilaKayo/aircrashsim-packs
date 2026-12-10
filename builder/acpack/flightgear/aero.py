# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The flight model's tables and parameters (formats.md §4.2, §4.3), derived offline from a JSBSim aircraft.

JSBSim's aerodynamics are whole-aircraft forces: each axis is a sum of functions of properties. This module
evaluates those functions with the aircraft held steady (no rates, controls neutral, gear down, out of ground effect,
no damage or ice), so each axis divided by q̄·S (and by the chord for pitch) is an aircraft-level coefficient:

- `wing.cl`, `wing.cd`: LIFT and DRAG against α, flaps up, at every α breakpoint the axes' tables have;
- `flaps`: at each flap breakpoint, ΔCl, ΔCd and ΔCm against flaps up, at α = 0, and the Vfe placard;
- the engine's static thrust, where the propeller's C_POWER at J = 0 absorbs the engine's power at full throttle
  (constant torque below the rated rpm), from C_THRUST at that rpm.

A property nothing sets reads as 0 and is listed in the notes, so a term it drops is visible. Numbers the FDM
doesn't hold (placards, cruise) come from the import config's `poh`, which names the handbook values.
"""

import math
import xml.etree.ElementTree as ElementTree

from .jsbsim import LENGTH, JsbsimError

RHO_SL = 1.225  # kg/m³, ISA sea level
SLUG_FT3 = 515.378818  # kg/m³ per slug/ft³
HP_W = 745.69987
G = 9.80665
FT = 0.3048
KT = 0.514444

ALPHA_PROPERTIES = {"aero/alpha-rad": 1.0, "aero/alpha-wing-rad": 1.0, "aero/alpha-deg": math.pi / 180.0}
FLAP_PROPERTY = "fcs/flap-pos-deg"


class AeroError(JsbsimError):
    pass


# Tables ---------------------------------------------------------------------------------------------------------------

def _numbers(text):
    return [float(x) for x in (text or "").split()]


def _lookup(keys, values, x):
    """Linear in x between breakpoints, clamped at the ends (as JSBSim's FGTable)."""
    if x <= keys[0]:
        return values[0]
    if x >= keys[-1]:
        return values[-1]
    for i in range(len(keys) - 1):
        if x <= keys[i + 1]:
            span = keys[i + 1] - keys[i]
            t = (x - keys[i]) / span if span else 0.0
            return values[i] + (values[i + 1] - values[i]) * t
    return values[-1]


class Table:
    """A JSBSim <table>: 1D (row), 2D (row, column) or 3D (row, column, table: <tableData breakPoint=...>)."""

    def __init__(self, element):
        self.vars = [(v.get("lookup") or "row", (v.text or "").strip()) for v in element.findall("independentVar")]
        if not self.vars and element.get("type") == "internal":
            self.vars = []
        data = element.findall("tableData")
        if not data:
            raise AeroError(f"table {element.get('name', '')}: no <tableData>")
        self.sheets = []
        for sheet in data:
            self.sheets.append((float(sheet.get("breakPoint", "0")), self._parse(sheet.text)))

    def _parse(self, text):
        rows = [_numbers(line) for line in (text or "").strip().splitlines() if line.split()]
        if len(self.vars) <= 1:
            keys = [r[0] for r in rows]
            return ("1d", keys, [r[1] for r in rows])
        columns = rows[0]
        keys = [r[0] for r in rows[1:]]
        cells = [r[1:] for r in rows[1:]]
        if any(len(c) != len(columns) for c in cells):
            raise AeroError("2D table rows don't match its column count")
        return ("2d", keys, columns, cells)

    def var(self, lookup):
        for kind, name in self.vars:
            if kind == lookup:
                return name
        return None

    @staticmethod
    def _sheet(sheet, row, column):
        if sheet[0] == "1d":
            return _lookup(sheet[1], sheet[2], row)
        _kind, keys, columns, cells = sheet
        per_row = [_lookup(columns, cells[i], column) for i in range(len(keys))]
        return _lookup(keys, per_row, row)

    def value(self, row, column=0.0, table=0.0):
        if len(self.sheets) == 1:
            return self._sheet(self.sheets[0][1], row, column)
        points = [b for b, _s in self.sheets]
        values = [self._sheet(s, row, column) for _b, s in self.sheets]
        return _lookup(points, values, table)

    def breakpoints(self, lookup="row"):
        sheet = self.sheets[0][1]
        if lookup == "row":
            return sheet[1]
        if lookup == "column" and sheet[0] == "2d":
            return sheet[2]
        if lookup == "table":
            return [b for b, _s in self.sheets]
        return []


# Functions ------------------------------------------------------------------------------------------------------------

class Evaluator:
    """Evaluates JSBSim function elements against a property environment and the file's named functions."""

    OPS = {
        "product": lambda xs: math.prod(xs),
        "sum": lambda xs: sum(xs),
        "difference": lambda xs: xs[0] - sum(xs[1:]),
        "quotient": lambda xs: xs[0] / xs[1] if xs[1] else 0.0,
        "pow": lambda xs: xs[0] ** xs[1],
        "abs": lambda xs: abs(xs[0]),
        "sqrt": lambda xs: math.sqrt(max(xs[0], 0.0)),
        "sin": lambda xs: math.sin(xs[0]),
        "cos": lambda xs: math.cos(xs[0]),
        "tan": lambda xs: math.tan(xs[0]),
        "min": lambda xs: min(xs),
        "max": lambda xs: max(xs),
        "avg": lambda xs: sum(xs) / len(xs),
        "toradians": lambda xs: math.radians(xs[0]),
        "todegrees": lambda xs: math.degrees(xs[0]),
        "lt": lambda xs: float(xs[0] < xs[1]),
        "le": lambda xs: float(xs[0] <= xs[1]),
        "gt": lambda xs: float(xs[0] > xs[1]),
        "ge": lambda xs: float(xs[0] >= xs[1]),
        "eq": lambda xs: float(xs[0] == xs[1]),
        "nq": lambda xs: float(xs[0] != xs[1]),
        "and": lambda xs: float(all(xs)),
        "or": lambda xs: float(any(xs)),
        "not": lambda xs: float(not xs[0]),
        "ifthen": lambda xs: xs[1] if xs[0] else xs[2],
        "integer": lambda xs: float(int(xs[0])),
        "mod": lambda xs: math.fmod(xs[0], xs[1]) if xs[1] else 0.0,
    }

    def __init__(self, functions: dict, environment: dict):
        self.functions = functions
        self.env = environment
        self.defaulted = set()
        self._stack = []

    def prop(self, name):
        name = name.strip()
        sign = 1.0
        if name.startswith("-"):
            sign, name = -1.0, name[1:]
        if name in self.env:
            return sign * self.env[name]
        if name in self.functions and name not in self._stack:
            self._stack.append(name)
            try:
                return sign * self.function(self.functions[name])
            finally:
                self._stack.pop()
        self.defaulted.add(name)
        return 0.0

    def function(self, element):
        """A <function>: its one operation, or a lone <table>, <property> or <value>."""
        children = [c for c in element if c.tag != "description"]
        if len(children) != 1:
            raise AeroError(f"function {element.get('name', '')}: expected one operation, found {len(children)}")
        return self.node(children[0])

    def node(self, element):
        tag = element.tag
        if tag in ("property", "p"):
            return self.prop(element.text or "")
        if tag in ("value", "v"):
            return float((element.text or "0").strip())
        if tag == "table":
            table = Table(element)
            row = self.prop(table.var("row")) if table.var("row") else 0.0
            column = self.prop(table.var("column")) if table.var("column") else 0.0
            sheet = self.prop(table.var("table")) if table.var("table") else 0.0
            return table.value(row, column, sheet)
        if tag in self.OPS:
            args = [self.node(c) for c in element if c.tag != "description"]
            if not args:
                raise AeroError(f"<{tag}> without arguments")
            return self.OPS[tag](args)
        raise AeroError(f"<{tag}> is not a JSBSim function this evaluator knows")


# The aircraft ---------------------------------------------------------------------------------------------------------

def _hold(metrics_imperial: dict, qbar_psf: float) -> dict:
    """The steady, neutral, clean state; α and flaps are set per sample."""
    env = {
        "aero/qbar-psf": qbar_psf, "aero/qbarUW-psf": qbar_psf, "aero/qbarUV-psf": qbar_psf,
        "aero/function/qbar-induced-psf": qbar_psf,
        "metrics/Sw-sqft": metrics_imperial["Sw"], "metrics/bw-ft": metrics_imperial["bw"],
        "metrics/cbarw-ft": metrics_imperial["cbar"],
        "aero/qbar-area": qbar_psf * metrics_imperial["Sw"],
        "aero/h_b-mac-ft": 100.0, "aero/h_b-cg-ft": 100.0,  # out of ground effect
        "aero/stall-hyst-norm": 0.0,
        "aero/beta-rad": 0.0, "aero/beta-deg": 0.0, "aero/mag-beta-rad": 0.0,
        "fcs/elevator-pos-rad": 0.0, "fcs/elevator-pos-deg": 0.0, "fcs/mag-elevator-pos-rad": 0.0,
        "fcs/rudder-pos-rad": 0.0, "fcs/left-aileron-pos-rad": 0.0, "fcs/right-aileron-pos-rad": 0.0,
        "velocities/p-aero-rad_sec": 0.0, "velocities/q-aero-rad_sec": 0.0, "velocities/r-aero-rad_sec": 0.0,
        "aero/alphadot-rad_sec": 0.0, "aero/betadot-rad_sec": 0.0,
    }
    # A fixed-gear aircraft multiplies its drag by its gear's drag coefficients: the gear in use is 1.
    for index in range(10):
        env[f"gear/drag-coef[{index}]"] = 1.0
    env["gear/drag-coef"] = 1.0
    env["gear/gear-pos-norm"] = 1.0
    return env


def _set_alpha(env, alpha_deg):
    rad = math.radians(alpha_deg)
    env["aero/alpha-rad"] = env["aero/alpha-wing-rad"] = rad
    env["aero/alpha-deg"] = alpha_deg
    env["aero/mag-alpha-rad"] = abs(rad)


class AeroModel:
    def __init__(self, jsb_reader, metrics: dict, qbar_psf: float = 16.0):
        aero = jsb_reader._section("aerodynamics")
        if aero is None:
            raise AeroError("no <aerodynamics>")
        self.functions = {f.get("name"): f for f in aero.findall("function") if f.get("name")}
        self.axes = {}
        for axis in aero.findall("axis"):
            name = axis.get("name", "").upper()
            self.axes[name] = axis.findall("function")
            for function in self.axes[name]:
                if function.get("name"):
                    self.functions.setdefault(function.get("name"), function)
        for needed in ("LIFT", "DRAG"):
            if needed not in self.axes:
                raise AeroError(f"no <axis name=\"{needed}\"> (only wind-axis aircraft are read)")
        self.imperial = {"Sw": metrics["wingAreaM2"] / FT ** 2, "bw": metrics["wingSpanM"] / FT,
                         "cbar": metrics["chordM"] / FT}
        self.qbar = qbar_psf
        self.defaulted = set()

    def coefficient(self, axis, alpha_deg, flap_deg):
        functions = self.axes.get(axis, [])
        if not functions:
            return 0.0
        env = _hold(self.imperial, self.qbar)
        _set_alpha(env, alpha_deg)
        env[FLAP_PROPERTY] = flap_deg
        evaluator = Evaluator(self.functions, env)
        total = sum(evaluator.function(f) for f in functions)
        self.defaulted |= evaluator.defaulted
        reference = self.qbar * self.imperial["Sw"] * (self.imperial["cbar"] if axis == "PITCH" else 1.0)
        return total / reference

    def breakpoints(self, axes, properties):
        """Breakpoints of every table on these properties, scaled by the property's factor (to degrees); exact, one
        per 0.0001."""
        points = {}
        for axis in axes:
            for function in self.axes.get(axis, []):
                for table in function.iter("table"):
                    parsed = Table(table)
                    for lookup in ("row", "column", "table"):
                        var = parsed.var(lookup)
                        if var in properties:
                            for b in parsed.breakpoints(lookup):
                                points.setdefault(round(b * properties[var], 4), b * properties[var])
        return sorted(points.values())


def flap_kinematics(jsb_reader):
    """The flap detents (deg) and full-travel time (s) of the kinematic driving fcs/flap-pos-deg, or None."""
    for section in ("flight_control", "system"):
        for root in [jsb_reader._section(section)] + [s for s in jsb_reader.root.findall(section)]:
            if root is None:
                continue
            for kinematic in root.iter("kinematic"):
                if (kinematic.findtext("output") or "").strip() != FLAP_PROPERTY:
                    continue
                settings = [(float(s.findtext("position")), float(s.findtext("time")))
                            for s in kinematic.iter("setting")]
                return [p for p, _t in settings], sum(t for _p, t in settings)
    return None


THROW_OUTPUTS = {"aileron": ("fcs/left-aileron-pos", "fcs/right-aileron-pos", "fcs/aileron-pos"),
                 "elevator": ("fcs/elevator-pos",), "rudder": ("fcs/rudder-pos",)}


def control_throws(jsb_reader) -> dict:
    """The largest deflection (deg) of each control surface, from the FCS aerosurface_scale writing its position."""
    throws = {}
    roots = [jsb_reader._section("flight_control")] + jsb_reader.root.findall("system")
    for root in roots:
        if root is None:
            continue
        for scale in root.iter("aerosurface_scale"):
            output = (scale.findtext("output") or "").strip()
            stem, _dash, unit = output.rpartition("-")
            for surface, stems in THROW_OUTPUTS.items():
                if stem not in stems or unit not in ("rad", "deg"):
                    continue
                limits = [float(scale.findtext(f"range/{end}") or 0) for end in ("min", "max")]
                gain = float(scale.findtext("gain") or 1.0)
                degrees = [abs(v * gain) if unit == "deg" else math.degrees(abs(v * gain)) for v in limits]
                throws[surface] = max(throws.get(surface, 0.0), round(max(degrees), 1))
    return throws


def _engine_files(jsb_reader, engine: dict):
    def load(name):
        for folder in ("Engines", "."):
            path = jsb_reader.aircraft_dir / folder / f"{name}.xml"
            if path.is_file():
                return ElementTree.parse(path).getroot()
        return None
    thruster = engine.get("thruster") or {}
    return load(engine["file"]), (load(thruster["file"]) if thruster.get("file") else None)


def _named_table(root, name):
    for table in root.iter("table"):
        if table.get("name") == name:
            return Table(table)
    return None


def static_thrust(jsb_reader, engine: dict):
    """(thrust N, static rpm, notes) for a piston engine with a fixed-pitch propeller, or None."""
    engine_xml, prop_xml = _engine_files(jsb_reader, engine)
    if engine_xml is None or prop_xml is None or engine_xml.tag != "piston_engine":
        return None
    max_hp = float(engine_xml.findtext("maxhp") or 0)
    max_rpm = float(engine_xml.findtext("maxrpm") or 0)
    diameter_el = prop_xml.find("diameter")
    unit = (diameter_el.get("unit") or "IN").upper() if diameter_el is not None else "IN"
    diameter = float(diameter_el.text) * LENGTH[unit] if diameter_el is not None else 0.0
    ct, cp = _named_table(prop_xml, "C_THRUST"), _named_table(prop_xml, "C_POWER")
    if not (max_hp and max_rpm and diameter and ct and cp):
        return None
    ct0, cp0 = ct.value(0.0), cp.value(0.0)
    if cp0 <= 0 or ct0 <= 0:
        return None
    # Absorbed power Cp ρ n³ D⁵ meets the engine's power P(n) = Pmax · n / nmax.
    n_max = max_rpm / 60.0
    p_max = max_hp * HP_W
    n = math.sqrt(p_max / n_max / (cp0 * RHO_SL * diameter ** 5))
    n = min(n, n_max)
    thrust = ct0 * RHO_SL * n ** 2 * diameter ** 4
    return thrust, n * 60.0, {
        "maxHp": max_hp, "maxRpm": max_rpm, "idleRpm": float(engine_xml.findtext("idlerpm") or 0),
        "diameterM": diameter, "ct0": ct0, "cp0": cp0}


def _vfe(poh, flap_deg):
    """The Vfe placard (KIAS) for a flap angle: the first `vfeKias` [upToDeg, kias] that covers it; 0 = none."""
    if flap_deg <= 0:
        return 0.0
    for up_to, kias in sorted(poh.get("vfeKias", [])):
        if flap_deg <= up_to + 1e-6:
            return float(kias)
    return 0.0


def derive_flight(jsb_reader, jsb: dict, config: dict, rig_params: dict) -> dict:
    """{"tables", "params", "notes"} for fm.tables.json and fm.params.json."""
    metrics = jsb["metrics"]
    notes = []
    if not (metrics.get("wingAreaM2") and metrics.get("wingSpanM") and metrics.get("chordM")):
        raise AeroError("metrics need wingarea, wingspan and chord")
    model = AeroModel(jsb_reader, metrics, config.get("aeroQbarPsf", 16.0))
    notes.append(f"aero coefficients: {jsb['file']}'s axes at qbar {model.qbar:g} psf, gear down, out of ground effect,"
                 " controls neutral, no rates, no damage or ice")

    alphas = model.breakpoints(("LIFT", "DRAG"), {k: math.degrees(v) for k, v in ALPHA_PROPERTIES.items()})
    cl = [round(model.coefficient("LIFT", a, 0.0), 5) for a in alphas]
    cd = [round(model.coefficient("DRAG", a, 0.0), 5) for a in alphas]
    stored = [round(a, 3) for a in alphas]
    tables = {
        "wing.cl": {"axes": [{"name": "alpha", "unit": "deg", "breakpoints": stored}], "columns": ["cl"],
                    "values": cl},
        "wing.cd": {"axes": [{"name": "alpha", "unit": "deg", "breakpoints": stored}], "columns": ["cd"],
                    "values": cd},
    }

    flap_points = model.breakpoints(("LIFT", "DRAG", "PITCH"), {FLAP_PROPERTY: 1.0})
    kinematics = flap_kinematics(jsb_reader)
    detents = kinematics[0] if kinematics else flap_points
    max_flap = max(detents + flap_points) if (detents or flap_points) else 0.0
    poh = config.get("poh", {})
    params = {}
    if max_flap > 0:
        rows = []
        flap_degrees = sorted(set(flap_points) | set(detents))
        for flap in flap_degrees:
            rows.append([round(model.coefficient("LIFT", 0.0, flap) - model.coefficient("LIFT", 0.0, 0.0), 5),
                         round(model.coefficient("DRAG", 0.0, flap) - model.coefficient("DRAG", 0.0, 0.0), 5),
                         round(model.coefficient("PITCH", 0.0, flap) - model.coefficient("PITCH", 0.0, 0.0), 5),
                         _vfe(poh, flap)])
        tables["flaps"] = {"axes": [{"name": "flapPosition", "unit": "0..1",
                                     "breakpoints": [round(f / max_flap, 5) for f in flap_degrees]}],
                           "columns": ["deltaCl", "deltaCd", "deltaCm", "vfeKias"],
                           "values": [x for row in rows for x in row]}
        params["flaps.maxDeg"] = max_flap
        params["flaps.detentsDeg"] = detents
        if rig_params.get("flaps.maxDeg") and abs(rig_params["flaps.maxDeg"] - max_flap) > 0.5:
            notes.append(f"the flap joints travel {rig_params['flaps.maxDeg']:g}°, the FDM's flaps {max_flap:g}°")
        if kinematics and kinematics[1] > 0:
            params["flaps.travelPerSecond"] = round(1.0 / kinematics[1], 4)
            notes.append(f"flaps: detents {detents} from the FCS kinematic, full travel in {kinematics[1]:g} s")
        notes.append("flaps: ΔCl, ΔCd and ΔCm at α 0 against flaps up; Vfe from the config's poh.vfeKias"
                     if poh.get("vfeKias") else
                     "flaps: ΔCl, ΔCd and ΔCm at α 0 against flaps up; no poh.vfeKias, so no Vfe placard")

    throws = control_throws(jsb_reader)
    for surface, degrees in sorted(throws.items()):
        name = f"control.{surface}.maxDeg"
        if rig_params.get(name) and abs(rig_params[name] - degrees) > 0.5:
            notes.append(f"{name} {degrees:g}° from the FCS; the animations' largest is {rig_params[name]:g}°")
        params[name] = degrees

    engines = jsb.get("engines", [])
    index = config.get("engine", 0)
    if engines and index < len(engines):
        thrust = static_thrust(jsb_reader, engines[index])
        if thrust:
            newtons, rpm, info = thrust
            params["engine.maxThrustN"] = round(newtons, 1)
            params["engine.maxRpm"] = info["maxRpm"]
            if info["idleRpm"]:
                params["engine.idleRpmFraction"] = round(info["idleRpm"] / info["maxRpm"], 4)
            notes.append(f"engine.maxThrustN: static thrust {newtons:.0f} N at {rpm:.0f} rpm, where the propeller's"
                         f" C_POWER(0) {info['cp0']:g} absorbs {info['maxHp']:g} hp at constant torque (sea level),"
                         f" C_THRUST(0) {info['ct0']:g}, diameter {info['diameterM']:.3f} m")
        else:
            notes.append("engine: not a piston engine with a fixed-pitch propeller table; thrust set by hand")

    for key, name in (("vneKias", "placard.vneKias"), ("cruiseThrottle", "start.cruiseThrottle"),
                      ("cruiseSpeedKts", "start.cruiseSpeedKts")):
        if key in poh:
            params[name] = poh[key]
    for key in ("stallCleanKcas", "stallFullFlapsKcas"):
        if key in poh:
            params[f"poh.{key}"] = poh[key]
    params["drag.parasiticCd"] = 0.0
    notes.append("drag.parasiticCd 0: wing.cd is the whole aircraft's drag, so nothing is added for the fuselage")

    if model.defaulted:
        notes.append("aero properties read as 0: " + ", ".join(sorted(model.defaulted)))
    return {"tables": tables, "params": params, "notes": notes}


def first_peak(values):
    """The lift curve's first maximum: the stall, not the separated flow's rise near 40°."""
    peak = values[0]
    for value in values[1:]:
        if value < peak:
            break
        peak = value
    return peak


def stall_speeds(tables: dict, params: dict, mass_kg: float) -> dict:
    """Stall speeds (KCAS, sea level) from the tables: clean, and with each flap row."""
    cl = tables.get("wing.cl")
    area = params.get("wing.areaM2")
    if not cl or not area or not mass_kg:
        return {}
    cl_max = first_peak(cl["values"])
    weight = mass_kg * G

    def speed(cl_value):
        return math.sqrt(2.0 * weight / (RHO_SL * area * cl_value)) / KT if cl_value > 0 else None
    out = {"clean": speed(cl_max)}
    flaps = tables.get("flaps")
    if flaps:
        width = len(flaps["columns"])
        for i, position in enumerate(flaps["axes"][0]["breakpoints"]):
            out[f"flaps {position:g}"] = speed(cl_max + flaps["values"][i * width])
    return out
