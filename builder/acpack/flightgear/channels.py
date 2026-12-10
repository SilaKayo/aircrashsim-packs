# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""FlightGear properties to our rig channels (formats.md §3.4).

Each rule matches a property path (leading slash dropped) and gives the channel, the channel's input range, and
`scale` and `offset`: the FlightGear value is channel × scale + offset, so a part whose resting FlightGear value isn't
0 (a circuit breaker, pushed in at 1) can rest at channel 0. Surface signs are then checked against the geometry
(model.py), so a wrong scale sign here is caught rather than shipped.

Gear channels carry FlightGear's gear index (gear.compression.0); the importer renames them to the leg names of the
JSBSim contacts. A pack's import config can add rules; its rules are tried first.
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    pattern: str
    channel: str  # may use \1 for a captured group
    low: float
    high: float
    scale: float = 1.0
    offset: float = 0.0

    def match(self, prop: str):
        found = re.fullmatch(self.pattern, prop)
        if not found:
            return None
        return found.expand(self.channel)


DEFAULT_RULES = (
    Rule(r"surface-positions/left-aileron-pos-norm", "surface.aileronL", -1, 1),
    Rule(r"surface-positions/right-aileron-pos-norm", "surface.aileronR", -1, 1),
    Rule(r"surface-positions/elevator-pos-norm", "surface.elevator", -1, 1, -1.0),
    Rule(r"surface-positions/rudder-pos-norm", "surface.rudder", -1, 1),
    Rule(r"surface-positions/flap-pos-norm", "surface.flaps", 0, 1),
    Rule(r"surface-positions/elevator-trim-tab-pos-norm", "surface.elevatorTrim", -1, 1, -1.0),
    Rule(r"controls/flight/elevator-trim", "surface.elevatorTrim", -1, 1, -1.0),
    Rule(r"engines/(?:engine(?:\[\d+\])?|active-engine)/rpm", "engine.propellerRpm", 0, 3000),
    Rule(r"gear/gear\[(\d+)\]/compression-norm", r"gear.compression.\1", 0, 1),
    Rule(r"gear/gear/compression-norm", "gear.compression.0", 0, 1),
    Rule(r"fdm/jsbsim/gear/unit\[(\d+)\]/compression-norm", r"gear.compression.\1", 0, 1),
    Rule(r"fdm/jsbsim/fcs/steer-pos-deg", "gear.steerDeg", -60, 60),
    Rule(r"fdm/jsbsim/gear/unit(?:\[0\])?/steering-angle-deg", "gear.steerDeg", -60, 60),
    Rule(r"controls/flight/aileron", "cockpit.yokeRoll", -1, 1),
    Rule(r"controls/flight/elevator", "cockpit.yokePitch", -1, 1, -1.0),
    Rule(r"controls/flight/rudder", "cockpit.pedals", -1, 1),
    Rule(r"controls/flight/flaps", "cockpit.flapLever", 0, 1),
    Rule(r"controls/engines/(?:current-engine|engine(?:\[0\])?)/throttle", "cockpit.throttle", 0, 1),
    Rule(r"controls/gear/brake-left", "cockpit.brake.0", 0, 1),
    Rule(r"controls/gear/brake-right", "cockpit.brake.1", 0, 1),
    Rule(r"instrumentation/airspeed-indicator/indicated-speed-kt", "telemetry.indicatedAirspeedKts", 0, 200),
    Rule(r"velocities/airspeed-kt", "telemetry.airspeedKts", 0, 200),
    Rule(r"instrumentation/altimeter/indicated-altitude-ft", "telemetry.altitudeFt", 0, 20000),
    Rule(r"instrumentation/vertical-speed-indicator/indicated-speed-fpm", "telemetry.verticalSpeedFpm", -2000, 2000),
    Rule(r"instrumentation/attitude-indicator/indicated-pitch-deg", "telemetry.pitchDeg", -90, 90),
    Rule(r"instrumentation/attitude-indicator/indicated-roll-deg", "telemetry.rollDeg", -180, 180),
    Rule(r"instrumentation/heading-indicator/indicated-heading-deg", "telemetry.headingDeg", 0, 360),
    Rule(r"engines/engine(?:\[\d+\])?/rpm-indicated", "telemetry.engineRpm", 0, 3000),
    Rule(r"sim/model/door-positions/([A-Za-z0-9_-]+)/position-norm", r"cosmetic.\1", 0, 1),
)


def rules_from_config(config_rules) -> tuple:
    return tuple(Rule(r["pattern"], r["channel"], r["low"], r["high"], r.get("scale", 1.0), r.get("offset", 0.0))
                 for r in config_rules)


def channel_for(prop: str, extra_rules=()):
    """(channel, rule) for a property path, or (None, None)."""
    prop = prop.strip().lstrip("/")
    for rule in tuple(extra_rules) + DEFAULT_RULES:
        channel = rule.match(prop)
        if channel:
            return channel, rule
    return None, None
