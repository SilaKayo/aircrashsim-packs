# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The flight model's tables and parameters, kept in the .blend as the text blocks fm.tables.json and fm.params.json
(blender-scene.md §4), and the handbook check made on them.

A table: {"axes": [{"name", "unit", "breakpoints"}] (one or two), "columns": [value names], "values": [...]}, the
values row-major with the columns innermost. Parameters: name -> number, string or list of numbers. Names starting
with `poh.` are the handbook's figures the check compares against; they aren't written to the pack.
"""

import json
import math

import bpy

TABLES_TEXT = "fm.tables.json"
PARAMS_TEXT = "fm.params.json"
G = 9.80665
RHO_SL = 1.225
KT = 0.514444
POLAR_FIELDS = ("liftSlopePerDeg", "zeroLiftAlphaDeg", "stallAlphaDeg", "postStallLiftFraction", "postStallWidthDeg",
                "profileCd", "postStallCd", "oswald", "cm0")
POH_TOLERANCE = 0.05  # a computed stall speed further than this from the handbook's is a warning


def _text(name):
    text = bpy.data.texts.get(name)
    return text.as_string() if text is not None else None


def load():
    """(tables, params, problems): the two text blocks, parsed."""
    problems = []
    parsed = {}
    for name in (TABLES_TEXT, PARAMS_TEXT):
        raw = _text(name)
        if raw is None:
            problems.append(f"no {name} text block")
            parsed[name] = {}
            continue
        try:
            value = json.loads(raw or "{}")
        except ValueError as error:
            problems.append(f"{name} is not JSON: {error}")
            value = {}
        if not isinstance(value, dict):
            problems.append(f"{name} must be a JSON object")
            value = {}
        parsed[name] = value
    return parsed[TABLES_TEXT], parsed[PARAMS_TEXT], problems


def table_problems(name, table) -> list:
    out = []
    axes = table.get("axes") if isinstance(table, dict) else None
    columns = table.get("columns") if isinstance(table, dict) else None
    values = table.get("values") if isinstance(table, dict) else None
    if not isinstance(axes, list) or not 1 <= len(axes) <= 2:
        return [f"table {name}: one or two axes needed"]
    if not isinstance(columns, list) or not columns or not all(isinstance(c, str) for c in columns):
        return [f"table {name}: columns must name its values"]
    size = len(columns)
    for axis in axes:
        points = axis.get("breakpoints", [])
        if not axis.get("name") or not isinstance(points, list) or len(points) < 2:
            out.append(f"table {name}: every axis needs a name and at least two breakpoints")
        elif any(b <= a for a, b in zip(points, points[1:])):
            out.append(f"table {name}: axis {axis['name']}'s breakpoints must increase")
        size *= len(points) if isinstance(points, list) else 0
    if not isinstance(values, list) or len(values) != size or not all(isinstance(v, (int, float)) for v in values):
        out.append(f"table {name}: {size} numbers expected in values")
    return out


def first_peak(values):
    """The lift curve's first maximum: the stall, not the separated flow's rise near 40°."""
    peak = values[0]
    for value in values[1:]:
        if value < peak:
            break
        peak = value
    return peak


def stall_kcas(tables, params, mass_kg, flap_position=0.0):
    """Sea-level stall speed (KCAS) from wing.cl, with the flap row at `flap_position` added; None if unknown."""
    cl, area = tables.get("wing.cl"), params.get("wing.areaM2")
    if not cl or not area or not mass_kg:
        return None
    cl_max = first_peak(cl["values"])
    flaps = tables.get("flaps")
    if flap_position and flaps:
        points = flaps["axes"][0]["breakpoints"]
        width = len(flaps["columns"])
        deltas = [flaps["values"][i * width] for i in range(len(points))]
        cl_max += _lerp(points, deltas, flap_position)
    if cl_max <= 0:
        return None
    return math.sqrt(2.0 * mass_kg * G / (RHO_SL * area * cl_max)) / KT


def _lerp(keys, values, x):
    if x <= keys[0]:
        return values[0]
    for i in range(len(keys) - 1):
        if x <= keys[i + 1]:
            t = (x - keys[i]) / (keys[i + 1] - keys[i])
            return values[i] + (values[i + 1] - values[i]) * t
    return values[-1]


AXES_TEXT = "fm.axes.json"
AXIS_NAMES = ("Pitch", "Roll", "Rudder", "Flaps", "Throttle", "Brake")
AXIS_FIELDS = {"instances": 1, "min": -1.0, "max": 1.0, "center": False, "deflectionRate": 1.75,
               "deflectionRateGain": 0.0, "returnRate": 2.5, "stepSize": 0.0, "momentary": False}


def default_axes(params: dict) -> dict:
    """A light single's command axes (formats.md §4.3): yokes and pedals that centre, a pitch axis that stays where
    the keys leave it and moves slowly near centre, flaps stepping through the detents, two toe brakes."""
    stick = dict(AXIS_FIELDS, center=True)
    detents = params.get("flaps.detentsDeg") or [0, 1, 2, 3]
    return {
        "Pitch": dict(stick, center=False, deflectionRate=0.4, deflectionRateGain=1.5),
        "Roll": stick,
        "Rudder": dict(stick),
        "Flaps": dict(AXIS_FIELDS, min=0.0, stepSize=round(1.0 / max(len(detents) - 1, 1), 6)),
        "Throttle": dict(AXIS_FIELDS, min=0.0),
        "Brake": dict(AXIS_FIELDS, instances=2, min=0.0, center=True, deflectionRate=3.0, returnRate=4.0),
    }


def load_axes() -> dict:
    raw = _text(AXES_TEXT)
    axes = json.loads(raw) if raw else {}
    return {name: dict(AXIS_FIELDS, **axes.get(name, {})) for name in AXIS_NAMES if name in axes}


def axes_problems() -> list:
    raw = _text(AXES_TEXT)
    if raw is None:
        return [f"no {AXES_TEXT} text block"]
    try:
        axes = json.loads(raw or "{}")
    except ValueError as error:
        return [f"{AXES_TEXT} is not JSON: {error}"]
    out = []
    for name, axis in axes.items():
        if name not in AXIS_NAMES:
            out.append(f"{AXES_TEXT}: unknown axis {name} (axes: {', '.join(AXIS_NAMES)})")
        elif not isinstance(axis, dict) or any(k not in AXIS_FIELDS for k in axis):
            out.append(f"{AXES_TEXT}: {name} has fields other than {', '.join(AXIS_FIELDS)}")
        elif axis.get("min", -1.0) >= axis.get("max", 1.0):
            out.append(f"{AXES_TEXT}: {name}'s min must be below its max")
    return out


def surface_polar(obj) -> dict:
    """A surface's polar: {"tables": "wing"} for aircraft-level tables, else its analytic parameters."""
    polar = obj.get("fm.polar", "analytic") or "analytic"
    if polar != "analytic":
        return {"tables": polar}
    return {field: obj.get(f"fm.polar.{field}") for field in POLAR_FIELDS}
