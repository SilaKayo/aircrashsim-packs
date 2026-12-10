# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""AC3D (.ac) reader, the mesh format of FlightGear aircraft.

AC3D is Y-up. FlightGear's model frame is x aft, y right, z up, and its loader maps an AC3D point (x, y, z) to
(x, -z, y). This reader returns the file's own coordinates; model.py does the mapping (AC_TO_FG).

An object's vertices are relative to the object; its `loc` and `rot` place it in its parent. This reader flattens
that: every mesh comes back with its vertices in the file's world coordinates, and keeps its path of group names.
"""

from dataclasses import dataclass, field

SURF_POLYGON = 0
SURF_CLOSED_LINE = 1
SURF_LINE = 2
SURF_SMOOTH = 0x10
SURF_TWO_SIDED = 0x20


class AcError(ValueError):
    pass


@dataclass
class Material:
    name: str
    rgb: tuple
    amb: tuple
    emis: tuple
    spec: tuple
    shi: float
    trans: float


@dataclass
class Surface:
    flags: int
    material: int
    refs: list  # [(vertex index, u, v)]

    @property
    def kind(self) -> int:
        return self.flags & 0x0F

    @property
    def smooth(self) -> bool:
        return bool(self.flags & SURF_SMOOTH)

    @property
    def two_sided(self) -> bool:
        return bool(self.flags & SURF_TWO_SIDED)


@dataclass
class Mesh:
    name: str
    groups: tuple  # names of the enclosing group objects, outermost first
    vertices: list  # [(x, y, z)] in file world coordinates
    surfaces: list
    texture: str = ""
    texrep: tuple = (1.0, 1.0)
    texoff: tuple = (0.0, 0.0)
    crease: float = 30.0


@dataclass
class AcFile:
    materials: list = field(default_factory=list)
    meshes: list = field(default_factory=list)


class _Reader:
    def __init__(self, text: str, source: str):
        self.text = text
        self.pos = 0
        self.source = source

    def line_number(self) -> int:
        return self.text.count("\n", 0, self.pos) + 1

    def error(self, message: str) -> AcError:
        return AcError(f"{self.source}:{self.line_number()}: {message}")

    def at_end(self) -> bool:
        self._skip_blank()
        return self.pos >= len(self.text)

    def _skip_blank(self):
        while self.pos < len(self.text) and self.text[self.pos] in " \t\r\n":
            self.pos += 1

    def line(self) -> str:
        self._skip_blank()
        end = self.text.find("\n", self.pos)
        if end < 0:
            end = len(self.text)
        line = self.text[self.pos:end].strip()
        self.pos = end + 1
        return line

    def peek_token(self) -> str:
        self._skip_blank()
        end = self.pos
        while end < len(self.text) and self.text[end] not in " \t\r\n":
            end += 1
        return self.text[self.pos:end]

    def chars(self, count: int) -> str:
        if self.pos < len(self.text) and self.text[self.pos] == "\r":
            self.pos += 1
        value = self.text[self.pos:self.pos + count]
        self.pos += count
        return value


def _quoted(rest: str) -> str:
    rest = rest.strip()
    if rest.startswith('"'):
        end = rest.find('"', 1)
        return rest[1:end] if end > 0 else rest[1:]
    return rest


def _floats(values, count, reader, what):
    try:
        numbers = [float(v) for v in values]
    except ValueError:
        raise reader.error(f"bad numbers in {what}") from None
    if len(numbers) != count:
        raise reader.error(f"{what} needs {count} numbers, got {len(numbers)}")
    return numbers


def _parse_material(line: str, reader) -> Material:
    name_end = line.find('"', line.find('"') + 1)
    name = _quoted(line[len("MATERIAL"):name_end + 1])
    tokens = line[name_end + 1:].split()
    values = {}
    i = 0
    while i < len(tokens):
        key = tokens[i]
        size = 3 if key in ("rgb", "amb", "emis", "spec") else 1
        values[key] = _floats(tokens[i + 1:i + 1 + size], size, reader, f"MATERIAL {key}")
        i += 1 + size
    return Material(name, tuple(values.get("rgb", (0.8,) * 3)), tuple(values.get("amb", (0.2,) * 3)),
                    tuple(values.get("emis", (0.0,) * 3)), tuple(values.get("spec", (0.5,) * 3)),
                    values.get("shi", [10.0])[0], values.get("trans", [0.0])[0])


def _mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _apply(rot, loc, point):
    return tuple(sum(rot[i][k] * point[k] for k in range(3)) + loc[i] for i in range(3))


_IDENTITY = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


def _parse_object(reader, kind: str, parent_rot, parent_loc, groups, out: AcFile):
    name = ""
    rot = _IDENTITY
    loc = (0.0, 0.0, 0.0)
    vertices = []
    surfaces = []
    texture = ""
    texrep = (1.0, 1.0)
    texoff = (0.0, 0.0)
    crease = 30.0
    while True:
        line = reader.line()
        if not line:
            raise reader.error(f"object {name!r} ends before its kids line")
        key, _, rest = line.partition(" ")
        if key == "name":
            name = _quoted(rest)
        elif key == "data":
            reader.chars(int(rest))
        elif key == "texture":
            texture = _quoted(rest)
        elif key == "texrep":
            texrep = tuple(_floats(rest.split(), 2, reader, "texrep"))
        elif key == "texoff":
            texoff = tuple(_floats(rest.split(), 2, reader, "texoff"))
        elif key == "rot":
            m = _floats(rest.split(), 9, reader, "rot")
            rot = [m[0:3], m[3:6], m[6:9]]
        elif key == "loc":
            loc = tuple(_floats(rest.split(), 3, reader, "loc"))
        elif key == "crease":
            crease = float(rest)
        elif key in ("url", "hidden", "locked", "folded", "subdiv"):
            pass
        elif key == "numvert":
            for _ in range(int(rest)):
                vertices.append(tuple(_floats(reader.line().split()[:3], 3, reader, "vertex")))
        elif key == "numsurf":
            for _ in range(int(rest)):
                surfaces.append(_parse_surface(reader))
        elif key == "kids":
            # Children are placed by this object's transform, which is placed by its parent's.
            world_rot = _mat_mul(parent_rot, rot)
            world_loc = _apply(parent_rot, parent_loc, loc)
            if kind == "poly":
                out.meshes.append(Mesh(name, groups, [_apply(world_rot, world_loc, v) for v in vertices], surfaces,
                                       texture, texrep, texoff, crease))
            child_groups = groups + (name,) if kind != "poly" and name else groups
            for _ in range(int(rest)):
                header = reader.line()
                if not header.startswith("OBJECT "):
                    raise reader.error(f"expected OBJECT, got {header[:40]!r}")
                _parse_object(reader, header.split()[1].lower(), world_rot, world_loc, child_groups, out)
            return
        else:
            raise reader.error(f"unknown line {line[:40]!r}")


def _parse_surface(reader) -> Surface:
    header = reader.line().split()
    if len(header) < 2 or header[0] != "SURF":
        raise reader.error("expected SURF")
    flags = int(header[1], 16)
    material = 0
    refs = []
    while True:
        key, _, rest = reader.line().partition(" ")
        if key == "mat":
            material = int(rest)
        elif key == "refs":
            for _ in range(int(rest)):
                parts = reader.line().split()
                index = int(parts[0])
                u, v = (float(parts[1]), float(parts[2])) if len(parts) >= 3 else (0.0, 0.0)
                refs.append((index, u, v))
            return Surface(flags, material, refs)
        else:
            raise reader.error(f"unknown surface line {key!r}")


def parse_ac(text: str, source: str = "<ac>") -> AcFile:
    reader = _Reader(text, source)
    header = reader.line()
    if not header.startswith("AC3D"):
        raise reader.error("not an AC3D file")
    out = AcFile()
    while not reader.at_end():
        line = reader.line()
        if line.startswith("MATERIAL"):
            out.materials.append(_parse_material(line, reader))
        elif line.startswith("OBJECT "):
            _parse_object(reader, line.split()[1].lower(), _IDENTITY, (0.0, 0.0, 0.0), (), out)
        else:
            raise reader.error(f"unexpected line {line[:40]!r}")
    for mesh in out.meshes:
        for surface in mesh.surfaces:
            if not 0 <= surface.material < max(len(out.materials), 1):
                raise AcError(f"{source}: {mesh.name}: material index {surface.material} out of range")
            for index, _u, _v in surface.refs:
                if not 0 <= index < len(mesh.vertices):
                    raise AcError(f"{source}: {mesh.name}: vertex index {index} out of range")
    return out


def read_ac(path) -> AcFile:
    from pathlib import Path
    data = Path(path).read_bytes()
    return parse_ac(data.decode("latin-1"), str(path))
