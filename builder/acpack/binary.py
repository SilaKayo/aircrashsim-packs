# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""rig.bin and flight.bin (formats.md §5): the chunked little-endian container and every chunk's records, written
from the records the Blender exporter puts in pack-data.json (already in the pack frame), and read back.
"""

import struct

MAJOR, MINOR = 1, 0
FLIGHT_MINOR = 2  # 1: the PNTS chunk (key points); 2: the PLTS chunk (widget plates)
KINDS = ("rotate", "translate", "spin")
POLAR_FIELDS = ("liftSlopePerDeg", "zeroLiftAlphaDeg", "stallAlphaDeg", "postStallLiftFraction", "postStallWidthDeg",
                "profileCd", "postStallCd", "oswald", "cm0")
GEAR_FLOATS = ("tireRadiusM", "travelM", "staticSagM", "dampingRatio", "reboundDampingScale",
               "bumpStopEngageFraction", "bumpStopStiffnessRatio", "frictionMu", "rollingResistance",
               "corneringStiffnessPerLoad")
AXIS_FLOATS = ("min", "max")
AXIS_RATES = ("deflectionRate", "deflectionRateGain", "returnRate", "stepSize")
STEER = ("locked", "steered", "castor")


class Writer:
    def __init__(self):
        self.parts = []

    def raw(self, fmt, *values):
        self.parts.append(struct.pack("<" + fmt, *values))

    def u8(self, v):
        self.raw("B", int(v))

    def i8(self, v):
        self.raw("b", int(v))

    def u16(self, v):
        self.raw("H", int(v))

    def u32(self, v):
        self.raw("I", int(v))

    def f32(self, v):
        self.raw("f", float(v))

    def string(self, text):
        data = (text or "").encode("utf-8")
        if len(data) > 0xFFFF:
            raise ValueError(f"string too long: {text[:40]}...")
        self.u16(len(data))
        self.parts.append(data)

    def vec3(self, v):
        if len(v) != 3:
            raise ValueError(f"vec3 expected, got {v}")
        self.raw("3f", *map(float, v))

    def quat(self, q):
        if len(q) != 4:
            raise ValueError(f"quaternion expected, got {q}")
        self.raw("4f", *map(float, q))

    def f32_list(self, values):
        self.u32(len(values))
        for v in values:
            self.f32(v)

    def pairs(self, pairs):
        self.u32(len(pairs))
        for x, y in pairs:
            self.f32(x)
            self.f32(y)

    def items(self, items, write):
        self.u32(len(items))
        for item in items:
            write(self, item)

    def bytes(self):
        return b"".join(self.parts)


def container(magic: bytes, chunks, minor=MINOR) -> bytes:
    out = Writer()
    out.parts.append(magic)
    out.u16(MAJOR)
    out.u16(minor)
    out.u32(len(chunks))
    for chunk_id, data in chunks:
        if len(chunk_id) != 4:
            raise ValueError(f"chunk id {chunk_id!r}")
        out.parts.append(chunk_id)
        out.u32(len(data))
        out.parts.append(data)
    return out.bytes()


def _chunk(write, value) -> bytes:
    w = Writer()
    write(w, value)
    return w.bytes()


# rig.bin --------------------------------------------------------------------------------------------------------------

def _joint(w, j):
    w.string(j["node"])
    w.string(j["mesh"])
    w.u8(j["kind"] if isinstance(j["kind"], int) else KINDS.index(j["kind"]))
    w.string(j["channel"])
    w.vec3(j["origin"])
    w.vec3(j["axis"])
    w.pairs(j["map"])


def rig_bin(joints) -> bytes:
    return container(b"ACRG", [(b"JNTS", _chunk(lambda w, js: w.items(js, _joint), joints))])


# flight.bin -----------------------------------------------------------------------------------------------------------

def _mass(w, m):
    w.f32(m["massKg"])
    w.vec3(m["inertia"])
    w.vec3(m["centerOfMass"])


def _panel(w, p):
    w.string(p["name"])
    w.vec3(p["origin"])
    w.quat(p["rotation"])
    for field in ("chordM", "spanM", "chordFraction"):
        w.f32(p[field])
    w.string(p["modulator"])
    w.f32(p["controlAlphaEffectiveness"])
    w.f32(p["fullScaleN"])


def _surface(w, s):
    w.string(s["name"])
    w.vec3(s["origin"])
    w.quat(s["rotation"])
    for field in ("incidenceDeg", "dynamicPressureRatio", "downwashRetained", "sweepDeg", "aspectRatioOverride"):
        w.f32(s[field])
    polar = s["polar"]
    if "tables" in polar:
        w.u8(0)
        w.string(polar["tables"])
    else:
        w.u8(1)
        for field in POLAR_FIELDS:
            w.f32(polar[field])
    w.items(s["panels"], _panel)


def _force(w, f):
    w.string(f["name"])
    w.string(f["role"])
    w.vec3(f["origin"])
    w.vec3(f["direction"])
    w.f32(f["fullScaleN"])


def _gear(w, g):
    w.string(g["name"])
    w.vec3(g["wheelCenter"])
    w.vec3(g["strutAxis"])
    for field in GEAR_FLOATS:
        w.f32(g[field])
    w.u8(g["steer"])
    w.f32(g["maxSteerDeg"])
    w.i8(g["brakeChannel"])
    w.f32(g["maxBrakeForceN"])


def _strike(w, s):
    w.string(s["part"])
    capsule = s["shape"] == "capsule"
    w.u8(1 if capsule else 0)
    w.vec3(s["origin"])
    w.quat(s["rotation"])
    if capsule:
        w.f32(s["radiusM"])
        w.f32(s["halfHeightM"])
    else:
        w.vec3(s["halfExtents"])


def _light(w, light):
    w.string(light["name"])
    spot = light["kind"] == "spot"
    w.u8(1 if spot else 0)
    w.vec3(light["origin"])
    w.vec3(light["direction"])
    w.vec3(light["color"])
    w.f32(light["strength"])
    w.string(light["blink"])
    w.f32(light["cycleSeconds"])
    if spot:
        for field in ("maxIntensity", "innerConeDeg", "outerConeDeg", "attenuationM"):
            w.f32(light[field])
    else:
        w.f32(light["glowScale"])
        w.f32(light["glowSizeM"])


def _propeller(w, p):
    w.string(p["joint"])
    w.f32(p["radiusM"])
    w.f32(p["blurRpm"])


def _eye(w, e):
    w.vec3(e["origin"])
    w.vec3(e["direction"])


def _table(w, item):
    name, table = item
    w.string(name)
    w.u32(len(table["axes"]))
    for axis in table["axes"]:
        w.string(axis["name"])
        w.string(axis.get("unit", ""))
        w.f32_list(axis["breakpoints"])
    w.u32(len(table["columns"]))
    for column in table["columns"]:
        w.string(column)
    w.f32_list(table["values"])


def _param(w, item):
    name, value = item
    w.string(name)
    if isinstance(value, str):
        w.u8(1)
        w.string(value)
    elif isinstance(value, (list, tuple)):
        w.u8(2)
        w.f32_list(value)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        w.u8(0)
        w.f32(value)
    else:
        raise ValueError(f"parameter {name}: {value!r} is not a number, string or list of numbers")


def _axis(w, item):
    name, axis = item
    w.string(name)
    w.u8(axis["instances"])
    for field in AXIS_FLOATS:
        w.f32(axis[field])
    w.u8(1 if axis["center"] else 0)
    for field in AXIS_RATES:
        w.f32(axis[field])
    w.u8(1 if axis["momentary"] else 0)


def _sound(w, s):
    w.string(s["name"])
    w.string(s["source"])
    w.string(s["channel"])
    w.u8(s["mode"])
    w.f32(s["trigger"])
    w.pairs(s["pitch"])
    w.pairs(s["volume"])
    w.vec3(s["origin"])
    w.f32(s["falloffM"])


def _point(w, p):
    w.string(p["name"])
    w.string(p["kind"])
    w.string(p["node"])
    w.vec3(p["origin"])
    w.quat(p["rotation"])
    w.string(p.get("role", ""))
    w.string(p.get("side", ""))
    w.string(p.get("seat", ""))
    w.items(p.get("tags", []), lambda w2, tag: w2.string(tag))


def _plate(w, p):
    w.string(p["name"])
    w.string(p["widget"])
    w.string(p["node"])
    w.vec3(p["origin"])
    w.quat(p["rotation"])
    w.f32(p["widthM"])
    w.f32(p["heightM"])
    w.items(p.get("hides", []), lambda w2, part: w2.string(part))


def flight_bin(flight: dict) -> bytes:
    chunks = [(b"MASS", _chunk(_mass, flight["mass"])),
              (b"SURF", _chunk(lambda w, v: w.items(v, _surface), flight["surfaces"])),
              (b"FRCE", _chunk(lambda w, v: w.items(v, _force), flight["forces"])),
              (b"GEAR", _chunk(lambda w, v: w.items(v, _gear), flight["gear"])),
              (b"STRK", _chunk(lambda w, v: w.items(v, _strike), flight["strikes"])),
              (b"LITE", _chunk(lambda w, v: w.items(v, _light), flight["lights"]))]
    if flight.get("propeller"):
        chunks.append((b"PROP", _chunk(_propeller, flight["propeller"])))
    chunks += [(b"EYEP", _chunk(_eye, flight["eyePoint"])),
               (b"TABL", _chunk(lambda w, v: w.items(sorted(v.items()), _table), flight["tables"])),
               (b"PARM", _chunk(lambda w, v: w.items(sorted(v.items()), _param), flight["params"])),
               (b"AXES", _chunk(lambda w, v: w.items(list(v.items()), _axis), flight["axes"])),
               (b"SNDS", _chunk(lambda w, v: w.items(v, _sound), flight["sounds"])),
               (b"PNTS", _chunk(lambda w, v: w.items(v, _point), flight.get("points", []))),
               (b"PLTS", _chunk(lambda w, v: w.items(v, _plate), flight.get("plates", [])))]
    return container(b"ACFL", chunks, FLIGHT_MINOR)


# Reading, for checks and tests ----------------------------------------------------------------------------------------

def read_container(data: bytes):
    """(magic, major, minor, {chunk id: bytes})."""
    magic = data[:4]
    major, minor, count = struct.unpack_from("<HHI", data, 4)
    offset, chunks = 12, {}
    for _ in range(count):
        chunk_id = data[offset:offset + 4]
        (size,) = struct.unpack_from("<I", data, offset + 4)
        chunks[chunk_id.decode("ascii")] = data[offset + 8:offset + 8 + size]
        offset += 8 + size
    if offset != len(data):
        raise ValueError(f"{len(data) - offset} bytes after the last chunk")
    return magic.decode("ascii"), major, minor, chunks


class Reader:
    def __init__(self, data: bytes):
        self.data, self.offset = data, 0

    def raw(self, fmt):
        values = struct.unpack_from("<" + fmt, self.data, self.offset)
        self.offset += struct.calcsize("<" + fmt)
        return values

    def u8(self):
        return self.raw("B")[0]

    def u16(self):
        return self.raw("H")[0]

    def u32(self):
        return self.raw("I")[0]

    def f32(self):
        return self.raw("f")[0]

    def string(self):
        size = self.u16()
        text = self.data[self.offset:self.offset + size].decode("utf-8")
        self.offset += size
        return text

    def vec3(self):
        return list(self.raw("3f"))

    def pairs(self):
        return [list(self.raw("2f")) for _ in range(self.u32())]

    def done(self):
        return self.offset == len(self.data)


def read_joints(data: bytes) -> list:
    r = Reader(data)
    joints = []
    for _ in range(r.u32()):
        joints.append({"node": r.string(), "mesh": r.string(), "kind": r.u8(), "channel": r.string(),
                       "origin": r.vec3(), "axis": r.vec3(), "map": r.pairs()})
    if not r.done():
        raise ValueError("JNTS: bytes left after the joints")
    return joints


def read_points(data: bytes) -> list:
    r = Reader(data)
    points = []
    for _ in range(r.u32()):
        point = {"name": r.string(), "kind": r.string(), "node": r.string(), "origin": r.vec3(),
                 "rotation": list(r.raw("4f")), "role": r.string(), "side": r.string(), "seat": r.string()}
        point["tags"] = [r.string() for _ in range(r.u32())]
        points.append(point)
    if not r.done():
        raise ValueError("PNTS: bytes left after the points")
    return points


def read_plates(data: bytes) -> list:
    r = Reader(data)
    plates = []
    for _ in range(r.u32()):
        plate = {"name": r.string(), "widget": r.string(), "node": r.string(), "origin": r.vec3(),
                 "rotation": list(r.raw("4f")), "widthM": r.f32(), "heightM": r.f32()}
        plate["hides"] = [r.string() for _ in range(r.u32())]
        plates.append(plate)
    if not r.done():
        raise ValueError("PLTS: bytes left after the plates")
    return plates
