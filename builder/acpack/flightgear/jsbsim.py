# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""JSBSim aircraft XML, read offline for the physical layout: metrics, mass and balance, contacts, propulsion.

JSBSim's structural frame is x aft, y right, z up, in the units each element names. FlightGear places the visual
model's origin at the VRP, so a structural point p is (p - VRP) in FlightGear's aircraft frame, the frame model.py
works in. Everything this module returns is in that frame, in SI units.
"""

import xml.etree.ElementTree as ElementTree
from pathlib import Path

LENGTH = {"IN": 0.0254, "FT": 0.3048, "M": 1.0, "CM": 0.01, "MM": 0.001}
AREA = {"FT2": 0.3048 ** 2, "M2": 1.0, "IN2": 0.0254 ** 2}
MASS = {"LBS": 0.45359237, "KG": 1.0, "SLUG": 14.593903}
INERTIA = {"SLUG*FT2": 14.593903 * 0.3048 ** 2, "KG*M2": 1.0}
SPRING = {"LBS/FT": 4.4482216 / 0.3048, "N/M": 1.0}
DAMPING = {"LBS/FT/SEC": 4.4482216 / 0.3048, "N/M/SEC": 1.0}


class JsbsimError(ValueError):
    pass


def _value(element, table, default_unit, what):
    if element is None:
        return None
    unit = (element.get("unit") or default_unit).upper()
    if unit not in table:
        raise JsbsimError(f"{what}: unknown unit {unit}")
    try:
        return float(element.text.strip()) * table[unit]
    except (AttributeError, ValueError):
        raise JsbsimError(f"{what}: not a number") from None


def _location(element, what):
    if element is None:
        return None
    scale = LENGTH.get((element.get("unit") or "IN").upper())
    if scale is None:
        raise JsbsimError(f"{what}: unknown unit {element.get('unit')}")
    return tuple(float((element.findtext(c) or "0").strip()) * scale for c in "xyz")


def _number(element, tag, default=0.0):
    text = element.findtext(tag) if element is not None else None
    try:
        return float(text.strip()) if text is not None and text.strip() else default
    except ValueError:
        return default


class Jsbsim:
    def __init__(self, aircraft_dir, fdm_name: str):
        self.aircraft_dir = Path(aircraft_dir)
        path = self.aircraft_dir / f"{fdm_name}.xml"
        if not path.is_file():
            raise JsbsimError(f"no JSBSim file {path.name}")
        self.path = path
        self.root = ElementTree.parse(path).getroot()
        if self.root.tag != "fdm_config":
            raise JsbsimError(f"{path.name}: root is <{self.root.tag}>, not <fdm_config>")

    def _section(self, tag):
        """A top-level section, following its file= attribute when it is kept in another file."""
        element = self.root.find(tag)
        if element is not None and element.get("file") and len(element) == 0:
            for candidate in (self.aircraft_dir / element.get("file"), self.aircraft_dir / f"{element.get('file')}.xml"):
                if candidate.is_file():
                    return ElementTree.parse(candidate).getroot()
            raise JsbsimError(f"<{tag} file={element.get('file')!r}> not found")
        return element

    def read(self) -> dict:
        metrics = self._section("metrics")
        if metrics is None:
            raise JsbsimError("no <metrics>")
        locations = {loc.get("name"): _location(loc, loc.get("name")) for loc in metrics.findall("location")}
        vrp = locations.get("VRP") or (0.0, 0.0, 0.0)

        def frame(p):
            return tuple(p[i] - vrp[i] for i in range(3)) if p is not None else None

        out = {
            "file": self.path.name,
            "metrics": {
                "wingAreaM2": _value(metrics.find("wingarea"), AREA, "FT2", "wingarea"),
                "wingSpanM": _value(metrics.find("wingspan"), LENGTH, "FT", "wingspan"),
                "chordM": _value(metrics.find("chord"), LENGTH, "FT", "chord"),
                "htailAreaM2": _value(metrics.find("htailarea"), AREA, "FT2", "htailarea"),
                "htailArmM": _value(metrics.find("htailarm"), LENGTH, "FT", "htailarm"),
                "vtailAreaM2": _value(metrics.find("vtailarea"), AREA, "FT2", "vtailarea"),
                "vtailArmM": _value(metrics.find("vtailarm"), LENGTH, "FT", "vtailarm"),
                "aeroReference": frame(locations.get("AERORP")),
                "eyePoint": frame(locations.get("EYEPOINT")),
                "vrpStructuralM": vrp,
            },
        }

        mass = self._section("mass_balance")
        if mass is not None:
            pointmasses = []
            for pm in mass.findall("pointmass"):
                pointmasses.append({"name": pm.get("name", ""),
                                    "massKg": _value(pm.find("weight"), MASS, "LBS", "pointmass weight") or 0.0,
                                    "position": frame(_location(pm.find("location"), "pointmass"))})
            out["mass"] = {
                "emptyKg": _value(mass.find("emptywt"), MASS, "LBS", "emptywt"),
                "emptyCenter": frame(_location(mass.find("location"), "CG")),
                "inertiaEmpty": tuple(_value(mass.find(t), INERTIA, "SLUG*FT2", t) or 0.0 for t in ("ixx", "iyy", "izz")),
                "pointmasses": pointmasses,
            }

        tanks = []
        propulsion = self._section("propulsion")
        engines = []
        if propulsion is not None:
            for tank in propulsion.findall("tank"):
                tanks.append({"type": tank.get("type", ""),
                              "contentsKg": _value(tank.find("contents"), MASS, "LBS", "tank contents") or 0.0,
                              "capacityKg": _value(tank.find("capacity"), MASS, "LBS", "tank capacity") or 0.0,
                              "position": frame(_location(tank.find("location"), "tank"))})
            for engine in propulsion.findall("engine"):
                thruster = engine.find("thruster")
                record = {"file": engine.get("file", ""), "position": frame(_location(engine.find("location"), "engine"))}
                if thruster is not None:
                    orient = thruster.find("orient")
                    record["thruster"] = {
                        "file": thruster.get("file", ""),
                        "position": frame(_location(thruster.find("location"), "thruster")),
                        "orientDeg": tuple(_number(orient, t) for t in ("roll", "pitch", "yaw")),
                        "sense": _number(thruster, "sense", 1.0),
                        "diameterM": self._propeller_diameter(thruster.get("file", "")),
                    }
                engines.append(record)
        out["tanks"] = tanks
        out["engines"] = engines

        contacts = []
        ground = self._section("ground_reactions")
        if ground is not None:
            for index, contact in enumerate(ground.findall("contact")):
                contacts.append({
                    "index": index,  # FlightGear's gear/gear[index]
                    "name": contact.get("name", f"contact{index}"),
                    "type": contact.get("type", "BOGEY"),
                    "position": frame(_location(contact.find("location"), "contact")),
                    "staticFriction": _number(contact, "static_friction"),
                    "dynamicFriction": _number(contact, "dynamic_friction"),
                    "rollingFriction": _number(contact, "rolling_friction"),
                    "springNPerM": _value(contact.find("spring_coeff"), SPRING, "LBS/FT", "spring_coeff") or 0.0,
                    "dampingNsPerM": _value(contact.find("damping_coeff"), DAMPING, "LBS/FT/SEC", "damping_coeff") or 0.0,
                    "maxSteerDeg": _number(contact, "max_steer"),
                    "brakeGroup": (contact.findtext("brake_group") or "NONE").strip().upper(),
                    "retractable": _number(contact, "retractable") != 0,
                })
        out["contacts"] = contacts
        return out

    def _propeller_diameter(self, name: str):
        for folder in ("Engines", "."):
            path = self.aircraft_dir / folder / f"{name}.xml"
            if path.is_file():
                root = ElementTree.parse(path).getroot()
                return _value(root.find("diameter"), LENGTH, "IN", "propeller diameter")
        return None
