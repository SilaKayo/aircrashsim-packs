# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""FlightGear sound XML to our sound records (formats.md §4.4).

The pack's import config picks the sounds to take, by their FlightGear <name>, and can give each one's channel,
mode, trigger, volume and pitch. Whatever it leaves out comes from the XML:

- the channel: the first <volume> or <pitch> property that maps to one (channels.py), or the config's `channel`
  with its `property` (the FlightGear property it stands for), `scale` (FlightGear units per channel unit) and
  `range`;
- the mode: looped 0, once 1, in-transit 2;
- volume and pitch: SimGear's terms sampled over the channel's range. Each term is fn(property) * factor, clamped
  to min and max; terms multiply and their offsets add. A property other than the driving one reads its value in
  the default state, or 1 when it has none (reported);
- the position, in the model frame, and max-dist as the fall-off distance; no <position> means a cockpit sound (0);
  the config's `position` and `falloffM` replace them.

Gains above 1, which SimGear allows, are capped at 1 and reported.
"""

import math

from .channels import channel_for
from .props import _alias_target

MODES = {"looped": 0, "once": 1, "in-transit": 2}
FUNCTIONS = {
    "": lambda v: v,
    "log": lambda v: math.log10(max(v, 1e-6)),
    "ln": lambda v: math.log(max(v, 1e-6)),
    "inv": lambda v: 1.0 / v if abs(v) > 1e-6 else 1e6,
    "abs": abs,
    "sqrt": lambda v: math.sqrt(max(v, 0.0)),
    "sqr": lambda v: v * v,
    "pow3": lambda v: v ** 3,
    "exp": lambda v: math.exp(min(v, 50.0)),
}


def _prop_path(node):
    prop = node.child("property")
    if prop is None:
        return ""
    if prop.alias is not None:
        target = _alias_target(prop)
        return target.value if target is not None else ""
    return prop.value.lstrip("/")


def _combine(terms, x, driving: str, scale: float, state, defaulted: set, base: float):
    """SimGear's volume or pitch at channel value x."""
    product, offsets = 1.0, 0.0
    for term in terms:
        path = _prop_path(term)
        if not path:
            v = 1.0
        elif path.lstrip("/") == driving:
            v = x * scale
        else:
            node = state.find(path) if state is not None else None
            if node is not None and node.value:
                try:
                    v = float(node.value)
                except ValueError:
                    v = 1.0
            else:
                defaulted.add(path)
                v = 1.0
        v = FUNCTIONS.get(term.text("type"), FUNCTIONS[""])(v)
        v *= term.number("factor", 1.0)
        if term.find("max") is not None and v > term.number("max"):
            v = term.number("max")
        if term.find("min") is not None and v < term.number("min"):
            v = term.number("min")
        offsets += term.number("offset", 0.0)
        if term.text("subtract").lower() in ("true", "1"):
            product = -v
        else:
            product *= v
    return (product if terms else base) + offsets


def convert_sounds(sound_tree, state, config: dict, rules=()) -> tuple:
    """(sounds, report). `sound_tree`: the read sound XML. Picks the config's `sounds`."""
    picked = config.get("sounds", {})
    fx = sound_tree.find("fx")
    report = {"skipped": [], "missingInXml": [], "defaulted": set(), "unmapped": []}
    found = {}
    if fx is not None:
        for kind in fx.children:
            name = kind.text("name")
            if name in picked:
                found[name] = kind
            elif name:
                report["skipped"].append(name)
    sounds = []
    for fg_name, override in picked.items():
        node = found.get(fg_name)
        if node is None:
            report["missingInXml"].append(fg_name)
            continue
        volumes, pitches = node.all("volume"), node.all("pitch")
        channel, rule = override.get("channel"), None
        driving, scale, low, high = "", 1.0, 0.0, 1.0
        candidates = [_prop_path(t) for t in volumes + pitches] + [node.text("property").lstrip("/")]
        for path in candidates:
            if not path:
                continue
            mapped, found_rule = channel_for(path, rules)
            if mapped and (channel is None or mapped == channel):
                channel, rule, driving = mapped, found_rule, path.lstrip("/")
                break
        if rule is not None:
            scale, low, high = rule.scale, rule.low, rule.high
        driving = override.get("property", driving).lstrip("/")
        if "range" in override:
            low, high = override["range"]
        if "scale" in override:
            scale = override["scale"]
        if not channel:
            report["unmapped"].append(fg_name)
            continue
        samples = [low + (high - low) * i / 8 for i in range(9)]
        defaulted = report["defaulted"]
        volume = override.get("volume") or [[round(x, 6), round(max(_combine(volumes, x, driving, scale, state,
                                                                             defaulted, 1.0), 0.0), 6)]
                                             for x in samples]
        pitch = override.get("pitch") or [[round(x, 6), round(max(_combine(pitches, x, driving, scale, state,
                                                                            defaulted, 1.0), 0.01), 6)]
                                          for x in samples]
        if any(y > 1.0 for _x, y in volume):
            report.setdefault("gainCapped", []).append(fg_name)
            volume = [[x, min(y, 1.0)] for x, y in volume]
        position = node.find("position")
        fg_position = tuple(position.number(c) for c in "xyz") if position is not None else None
        sounds.append({
            "name": override.get("name", fg_name),
            "fgName": fg_name,
            "file": node.text("path"),
            "channel": channel,
            "mode": override.get("mode", MODES.get(node.text("mode") or "once", 1)),
            "trigger": override.get("trigger", 0.5),
            "volume": _simplify(volume),
            "pitch": _simplify(pitch),
            "position": tuple(override["position"]) if "position" in override else fg_position,
            "falloffM": override.get("falloffM", node.number("max-dist", 0.0) if fg_position else 0.0),
        })
    report["defaulted"] = sorted(report["defaulted"])
    return sounds, report


def _simplify(pairs):
    """Drop points that lie on the line between their neighbours."""
    if len(pairs) <= 2:
        return pairs
    kept = [pairs[0]]
    for point, following in zip(pairs[1:], pairs[2:]):
        (x0, y0), (x1, y1), (x2, y2) = kept[-1], point, following
        expected = y0 + (y2 - y0) * (x1 - x0) / (x2 - x0) if x2 != x0 else y1
        if abs(expected - y1) > 1e-4:
            kept.append(point)
    kept.append(pairs[-1])
    return kept
