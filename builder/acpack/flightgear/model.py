# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""A FlightGear aircraft's model as a tree of parts, joints and selections, ready for the Blender scene.

The tree is built the way SimGear builds its scene graph:

- a model XML's <path> loads an .ac file: its group objects become groups, its poly objects meshes;
- each <model> loads a submodel, as a group named by its <name>, placed by its <offsets> inside its parent's frame;
- each <animation> wraps the objects it names, in file order: it is inserted between each named object and that
  object's parent, so the first animation on a part ends up outermost and a later one closer to the part. An
  animation's own <name> names the wrapper, so later animations can move it as a whole.

Rotate, translate and spin animations become joints with a channel and a map (formats.md §3.2, §3.4). Select
animations, and submodel conditions, are evaluated against the aircraft's default state (its -set file, then the
import config's `state`); parts hidden there go to the Reference collection. A property with no value reads as 0,
as in FlightGear, and every such property is reported.

Coordinates are FlightGear's aircraft frame (x aft, y right, z up, metres) until `to_blender`.
"""

import fnmatch
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from .ac3d import SURF_CLOSED_LINE, SURF_LINE, read_ac
from .channels import channel_for, rules_from_config
from .props import Node, PropsReader, Undecided, _alias_target, evaluate

# Matrices are 4x4 lists of rows, acting on column vectors.

IDENTITY = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
AC_TO_FG = [[1.0, 0.0, 0.0, 0.0], [0.0, 0.0, -1.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0]]


def mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def mat_point(m, p):
    return tuple(m[i][0] * p[0] + m[i][1] * p[1] + m[i][2] * p[2] + m[i][3] for i in range(3))


def mat_vector(m, v):
    return tuple(m[i][0] * v[0] + m[i][1] * v[1] + m[i][2] * v[2] for i in range(3))


def _rot(axis: str, degrees: float):
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    if axis == "x":
        r = [[1, 0, 0], [0, c, -s], [0, s, c]]
    elif axis == "y":
        r = [[c, 0, s], [0, 1, 0], [-s, 0, c]]
    else:
        r = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
    return [[float(x) for x in row] + [0.0] for row in r] + [[0.0, 0.0, 0.0, 1.0]]


def offsets_matrix(offsets) -> list:
    """<offsets>: pitch about y, then roll about x, then heading about z, then the x-m, y-m, z-m translation."""
    if offsets is None:
        return IDENTITY
    m = mat_mul(_rot("z", offsets.number("heading-deg")),
                mat_mul(_rot("x", offsets.number("roll-deg")), _rot("y", offsets.number("pitch-deg"))))
    m[0][3], m[1][3], m[2][3] = offsets.number("x-m"), offsets.number("y-m"), offsets.number("z-m")
    return m


def rotate_about(point, pivot, axis, degrees):
    """Rodrigues: `point` turned about the line through `pivot` along unit `axis`, right-handed."""
    p = [point[i] - pivot[i] for i in range(3)]
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    dot = sum(p[i] * axis[i] for i in range(3))
    cross = (axis[1] * p[2] - axis[2] * p[1], axis[2] * p[0] - axis[0] * p[2], axis[0] * p[1] - axis[1] * p[0])
    return tuple(pivot[i] + p[i] * c + cross[i] * s + axis[i] * dot * (1 - c) for i in range(3))


def _unit(v):
    length = math.sqrt(sum(x * x for x in v))
    if length < 1e-12:
        raise ValueError("zero-length axis")
    return tuple(x / length for x in v)


OCCUPANT = re.compile(r"pilot|passenger|crew|human", re.IGNORECASE)


def is_occupant(name: str, path: str) -> bool:
    """A <model> that seats a person: its name or path says pilot, copilot, passenger, crew or human."""
    return bool(OCCUPANT.search(name or "") or OCCUPANT.search(path or ""))


def fg_to_blender(p):
    """FlightGear aircraft frame to the prepared scene (nose towards -Y, up +Z): a turn about z, no mirroring."""
    return (-p[1], p[0], p[2])


@dataclass
class Item:
    name: str
    kind: str  # group, mesh, joint, select
    named: bool = False  # can an animation find it by name
    parent: "Item" = None
    children: list = field(default_factory=list)
    mesh: object = None  # ac3d.Mesh, vertices in its file's coordinates
    matrix: list = None  # mesh file coordinates to the aircraft frame
    materials: list = None  # the .ac file's materials
    texture_path: Path = None
    joint: dict = None
    hidden: bool = False
    reason: str = ""  # why it is hidden
    source: str = ""  # the file it came from, relative to the aircraft folder
    cockpit: bool = False

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def visible(self) -> bool:
        item = self
        while item is not None:
            if item.hidden:
                return False
            item = item.parent
        return True

    def world_vertices(self):
        return [mat_point(self.matrix, v) for v in self.mesh.vertices]


def _attach(child: Item, parent: Item, index: int = None):
    child.parent = parent
    if index is None:
        parent.children.append(child)
    else:
        parent.children.insert(index, child)


def _detach(child: Item):
    child.parent.children.remove(child)
    child.parent = None


def _wrap(targets, wrapper: Item):
    """Insert `wrapper` between the targets and their parent. Targets under other parents get a copy each."""
    by_parent = {}
    for target in targets:
        by_parent.setdefault(id(target.parent), (target.parent, []))[1].append(target)
    wrappers = []
    for n, (parent, group) in enumerate(by_parent.values()):
        item = wrapper if n == 0 else Item(f"{wrapper.name}.{n}", wrapper.kind, wrapper.named, joint=wrapper.joint,
                                          hidden=wrapper.hidden, reason=wrapper.reason, source=wrapper.source,
                                          cockpit=wrapper.cockpit)
        index = min(parent.children.index(t) for t in group)
        for target in group:
            _detach(target)
            _attach(target, item)
        _attach(item, parent, index)
        wrappers.append(item)
    return wrappers


class FlightGearModel:
    """Loads an aircraft folder. `config` is the pack's import config (docs/flightgear-import.md §5)."""

    def __init__(self, aircraft_dir, config: dict = None):
        self.aircraft_dir = Path(aircraft_dir)
        self.config = config or {}
        set_name = self.config.get("set", f"{self.aircraft_dir.name}-set.xml")
        # FlightGear names the aircraft by its folder; a clone may sit under another name, so the -set file decides.
        fg_name = self.config.get("name", set_name[:-len("-set.xml")] if set_name.endswith("-set.xml") else "")
        roots = {f"Aircraft/{name}": self.aircraft_dir for name in {self.aircraft_dir.name, fg_name} if name}
        roots.update({prefix: Path(folder) for prefix, folder in self.config.get("searchRoots", {}).items()})
        self.reader = PropsReader(roots)
        self.rules = rules_from_config(self.config.get("channels", []))
        self.report = {"missing": [], "excluded": [], "unmapped": [], "unknownObjects": [], "ignoredTypes": {},
                       "undecided": [], "defaulted": set(), "inactive": [], "frozen": [], "signFlipped": [],
                       "signErrors": []}
        self._ac_cache = {}
        self.state = None
        self.root = None
        self.occupants = []  # the submodels that seat a person: {"name", "path", "position"} in the aircraft frame

    # Loading -------------------------------------------------------------------------------------------------------

    def relative(self, path: Path) -> str:
        try:
            return Path(path).resolve().relative_to(self.aircraft_dir.resolve()).as_posix()
        except ValueError:
            return str(path)

    def load(self) -> Item:
        set_file = self.aircraft_dir / self.config.get("set", f"{self.aircraft_dir.name}-set.xml")
        self.state = self.reader.read(set_file)
        for path, value in self.config.get("state", {}).items():
            node = self.state
            for part in path.strip("/").split("/"):
                name, _, index = part.partition("[")
                node = node.child(name, int(index[:-1]) if index else 0, create=True)
            node.value = str(value)
        model_path = self.state.text("sim/model/path")
        resolved = self.reader.resolve(model_path, self.aircraft_dir) if model_path else None
        if resolved is None:
            raise ValueError(f"{set_file.name}: sim/model/path {model_path!r} not found")
        self.root = Item("Aircraft", "group")
        self._load_model(resolved, IDENTITY, self.root, "", depth=0, overlay=None, cockpit=False)
        self._classify()
        self._override_joints()
        self._check_signs()
        self.report["missing"] += [{"include": name, "from": self.relative(Path(asking))}
                                   for name, asking in self.reader.missing]
        self.report["defaulted"] = sorted(self.report["defaulted"])
        return self.root

    def _is_cockpit(self, relative: str) -> bool:
        return any(fnmatch.fnmatch(relative, pattern) for pattern in self.config.get("cockpit", []))

    def _excluded(self, relative: str) -> bool:
        return any(fnmatch.fnmatch(relative, pattern) for pattern in self.config.get("exclude", []))

    def _resolve(self, name: str, base_dir: Path):
        return self.reader.resolve(name, base_dir)

    def _load_model(self, path: Path, world, parent: Item, name: str, depth: int, overlay, cockpit: bool) -> Item:
        if depth > 16:
            raise ValueError(f"submodel depth exceeded at {path}")
        relative = self.relative(path)
        cockpit = cockpit or self._is_cockpit(relative)
        group = Item(name or Path(path).stem, "group", named=bool(name), source=relative, cockpit=cockpit)
        _attach(group, parent)
        if path.suffix.lower() == ".ac":
            self._add_ac(path, world, group, cockpit)
            return group

        tree = self.reader.read(path)
        if overlay is not None:
            _merge(overlay, tree)
        matrix = mat_mul(world, offsets_matrix(tree.find("offsets")))
        ac_name = tree.text("path")
        if ac_name:
            ac_path = self._resolve(ac_name, path.parent)
            if ac_path is None:
                self.report["missing"].append({"model": ac_name, "from": relative})
            else:
                self._add_ac(ac_path, matrix, group, cockpit)

        for sub in tree.all("model"):
            sub_name = sub.text("name")
            sub_path_name = sub.text("path")
            if is_occupant(sub_name, sub_path_name):
                # Recorded even when the person's model is missing or excluded: only where it sits is needed
                place = mat_mul(matrix, offsets_matrix(sub.find("offsets")))
                self.occupants.append({"name": sub_name or Path(sub_path_name).stem, "path": sub_path_name,
                                       "position": tuple(mat_point(place, (0.0, 0.0, 0.0)))})
            sub_path = self._resolve(sub_path_name, path.parent) if sub_path_name else None
            if sub_path is None:
                self.report["missing"].append({"model": sub_path_name or "(no path)", "from": relative,
                                               "name": sub_name})
                continue
            if self._excluded(self.relative(sub_path)):
                self.report["excluded"].append(self.relative(sub_path))
                continue
            container = group
            if sub.find("condition") is not None:
                container = Item(f"{sub_name or sub_path.stem}.select", "select", source=relative, cockpit=cockpit)
                _attach(container, group)
                self._select(container, sub.find("condition"), tree, f"submodel {sub_name or sub_path_name}")
            self._load_model(sub_path, mat_mul(matrix, offsets_matrix(sub.find("offsets"))), container, sub_name,
                             depth + 1, sub.find("overlay"), cockpit)

        for light in tree.all("light"):
            self._light(light, matrix, group, relative)
        for kind in ("text", "particlesystem"):
            for node in tree.all(kind):
                if node.text("name"):
                    _attach(Item(node.text("name"), "group", named=True, source=relative, cockpit=cockpit), group)

        for animation in tree.all("animation"):
            self._animate(animation, group, matrix, tree, relative)
        return group

    def _light(self, light: Node, matrix, group: Item, relative: str):
        """A <light> (FlightGear's compositor lights): where it is, where it points, its colour and reach."""
        position = tuple(light.number(f"position/{c}-m") for c in "xyz")
        direction = None
        if light.find("direction/lookat-x-m") is not None:
            target = tuple(light.number(f"direction/lookat-{c}-m") for c in "xyz")
            direction = tuple(target[i] - position[i] for i in range(3))
        elif light.find("direction/x") is not None:
            direction = tuple(light.number(f"direction/{c}") for c in "xyz")
        colour = tuple(light.number(f"diffuse/{c}") for c in "rgb")
        if max(colour) < 0.2:  # FlightGear lights often carry their colour in ambient
            colour = max(colour, tuple(light.number(f"ambient/{c}") for c in "rgb"), key=max)
        data = {
            "type": light.text("type", "point"),
            "position": mat_point(matrix, position),
            "direction": _unit(mat_vector(matrix, direction)) if direction and any(direction) else None,
            "colour": colour,
            "rangeM": light.number("range-m", 0.0),
            "cutoffDeg": light.number("spot-cutoff", 0.0),
            "exponent": light.number("spot-exponent", 0.0),
            "file": relative,
        }
        _attach(Item(light.text("name") or "light", "light", named=bool(light.text("name")), joint=data,
                     source=relative), group)

    def _add_ac(self, path: Path, matrix, group: Item, cockpit: bool):
        key = str(Path(path).resolve())
        if key not in self._ac_cache:
            self._ac_cache[key] = read_ac(path)
        ac = self._ac_cache[key]
        relative = self.relative(path)
        to_frame = mat_mul(matrix, AC_TO_FG)
        groups = {(): group}
        for mesh in ac.meshes:
            parent = group
            for depth in range(1, len(mesh.groups) + 1):
                key_groups = mesh.groups[:depth]
                if key_groups not in groups:
                    item = Item(key_groups[-1], "group", named=True, source=relative, cockpit=cockpit)
                    _attach(item, groups[key_groups[:-1]])
                    groups[key_groups] = item
                parent = groups[key_groups]
            texture = self._texture(mesh.texture, Path(path)) if mesh.texture else None
            if mesh.texture and texture is None:
                self.report["missing"].append({"texture": mesh.texture, "from": relative})
            item = Item(mesh.name or "mesh", "mesh", named=bool(mesh.name), mesh=mesh, matrix=to_frame,
                        materials=ac.materials, texture_path=texture, source=relative, cockpit=cockpit)
            _attach(item, parent)

    def _texture(self, name: str, ac_path: Path):
        """A texture beside the .ac file, else in a parent folder up to the aircraft's, as FlightGear finds it."""
        folder = ac_path.parent.resolve()
        top = self.aircraft_dir.resolve()
        while True:
            found = self._resolve(name, folder)
            if found is not None:
                return found
            if folder == top or top not in folder.parents:
                return None
            folder = folder.parent

    def _find(self, scope: Item, name: str):
        return [item for item in scope.walk() if item.named and item.name == name and item is not scope] or \
            ([scope] if scope.named and scope.name == name else [])

    # Animations ----------------------------------------------------------------------------------------------------

    def _select(self, item: Item, condition, tree: Node, what: str):
        defaulted = set()
        try:
            shown = evaluate(condition, self.state, tree, defaulted)
        except Undecided as error:
            self.report["undecided"].append({"what": what, "file": item.source, "unknown": str(error)})
            shown = True
        self.report["defaulted"].update(defaulted)
        if not shown:
            item.hidden = True
            item.reason = f"{what}: condition false in the default state"

    def _animate(self, animation: Node, scope: Item, matrix, tree: Node, relative: str):
        kind = animation.text("type")
        names = [node.text() for node in animation.all("object-name")]
        targets = []
        for name in names:
            found = self._find(scope, name)
            if not found:
                self.report["unknownObjects"].append({"object": name, "animation": kind, "file": relative})
            targets += [item for item in found if item not in targets]
        anim_name = animation.text("name")

        if kind == "select":
            if not targets:
                return
            item = Item(anim_name or f"{targets[0].name}.select", "select", named=bool(anim_name), source=relative,
                        cockpit=targets[0].cockpit)
            condition = animation.find("condition")
            if condition is not None:
                self._select(item, condition, tree, f"select {', '.join(names)}")
            _wrap(targets, item)
            return

        if kind in ("rotate", "translate", "spin") and targets:
            condition = animation.find("condition")
            if condition is not None:
                defaulted = set()
                try:
                    active = evaluate(condition, self.state, tree, defaulted)
                except Undecided:
                    active = True
                self.report["defaulted"].update(defaulted)
                if not active:
                    self.report["inactive"].append({"animation": kind, "objects": names, "file": relative})
                    if anim_name:
                        _wrap(targets, Item(anim_name, "group", named=True, source=relative))
                    return
            joint = self._joint(animation, kind, matrix, tree, targets, relative)
            if self._frozen(anim_name or f"{targets[0].name}.{kind}", joint):
                self.report["frozen"].append({"animation": kind, "objects": names, "property": joint["property"],
                                              "expression": joint["expression"], "file": relative})
                if anim_name:
                    _wrap(targets, Item(anim_name, "group", named=True, source=relative))
                return
            item = Item(anim_name or f"{targets[0].name}.{kind}", "joint", named=bool(anim_name), joint=joint,
                        source=relative, cockpit=targets[0].cockpit)
            if not joint["channel"]:
                self.report["unmapped"].append({"joint": item.name, "objects": names, "animation": kind,
                                                "property": joint["property"], "expression": joint["expression"],
                                                "file": relative})
            _wrap(targets, item)
            return

        self.report["ignoredTypes"][kind] = self.report["ignoredTypes"].get(kind, 0) + 1
        if anim_name and targets:
            _wrap(targets, Item(anim_name, "group", named=True, source=relative))

    def _frozen(self, name: str, joint: dict) -> bool:
        """The import config's `freeze`: animations kept still (the parts stay where they are modelled), matched on
        the joint's name, its property or any property its expression reads."""
        patterns = self.config.get("freeze", [])
        keys = [name, joint["property"].lstrip("/")] + [p.lstrip("/") for p in joint["expression"]]
        return any(fnmatch.fnmatch(key, pattern) for key in keys if key for pattern in patterns)

    def _input(self, animation: Node, tree: Node):
        """The animation's input property path, and every property its <expression> reads."""
        node = animation.child("property")
        if node is not None and node.alias is not None:
            target = _alias_target(node)
            return (target.value if target is not None else ""), []
        if node is not None and node.value:
            return node.value, []
        expression = animation.child("expression")
        if expression is not None:
            reads = []
            for item in _walk(expression):
                if item.name == "property":
                    if item.alias is not None:
                        target = _alias_target(item)
                        reads.append(target.value if target is not None else item.alias)
                    elif item.value:
                        reads.append(item.value)
            return None, reads
        return None, []

    def _joint(self, animation: Node, kind: str, matrix, tree: Node, targets, relative: str) -> dict:
        unit = "m" if kind == "translate" else "deg"
        axis_node = animation.child("axis")
        center = (0.0, 0.0, 0.0)
        axis = None
        if axis_node is not None and axis_node.find("x1-m") is not None:
            p1 = tuple(axis_node.number(f"{c}1-m") for c in "xyz")
            p2 = tuple(axis_node.number(f"{c}2-m") for c in "xyz")
            center, axis = p1, tuple(p2[i] - p1[i] for i in range(3))
        elif axis_node is not None and axis_node.find("object-name") is not None:
            line_name = axis_node.text("object-name")
            lines = [i for i in self._find(self.root, line_name) if i.kind == "mesh"]
            if lines:
                points = lines[0].world_vertices()[:2]
                lines[0].hidden, lines[0].reason = True, "axis line"
                # Already in the aircraft frame: express in this file's frame by undoing `matrix`.
                inverse = _rigid_inverse(matrix)
                p1, p2 = mat_point(inverse, points[0]), mat_point(inverse, points[1])
                center, axis = p1, tuple(p2[i] - p1[i] for i in range(3))
            else:
                self.report["unknownObjects"].append({"object": line_name, "animation": "axis", "file": relative})
        elif axis_node is not None:
            axis = tuple(axis_node.number(c) for c in "xyz")
        center_node = animation.child("center")
        if center_node is not None:
            center = tuple(center_node.number(f"{c}-m") for c in "xyz")
        if axis is None or all(abs(a) < 1e-12 for a in axis):
            axis = (0.0, 0.0, 1.0)
            self.report["undecided"].append({"what": f"{kind} {targets[0].name}: no axis, z assumed", "file": relative})

        prop, reads = self._input(animation, tree)
        channel, rule = channel_for(prop, self.rules) if prop else (None, None)
        low, high, scale, shift = (rule.low, rule.high, rule.scale, rule.offset) if rule else (0.0, 1.0, 1.0, 0.0)

        interpolation = [(e.number("ind"), e.number("dep")) for e in (animation.child("interpolation") or Node(""))
                         .all("entry")]
        factor = animation.number("factor", 1.0)
        offset = animation.number(f"offset-{unit}", 0.0)
        lower = animation.number(f"min-{unit}", float("nan"))
        upper = animation.number(f"max-{unit}", float("nan"))
        if kind == "spin":
            interpolation, offset = [], 0.0

        def value(channel_input: float) -> float:
            v = channel_input * scale + shift
            if interpolation:
                out = _table(interpolation, v)
            else:
                out = v * factor + offset
            if not math.isnan(lower):
                out = max(lower, out)
            if not math.isnan(upper):
                out = min(upper, out)
            return out * 6.0 if kind == "spin" else out  # spin: rpm to degrees per second

        inputs = {low, high}
        if interpolation:
            inputs.update((ind - shift) / scale for ind, _ in interpolation if scale)
        elif factor and scale:
            for limit in (lower, upper):
                if not math.isnan(limit):
                    inputs.add(((limit - offset) / factor - shift) / scale)
        inputs = sorted(x for x in inputs if low <= x <= high)
        rig_map = [[round(x, 6), round(value(x), 6)] for x in inputs]

        world_center = mat_point(matrix, center)
        world_axis = _unit(mat_vector(matrix, axis))
        if kind == "translate":
            points = [p for t in targets for m in t.walk() if m.kind == "mesh" for p in m.world_vertices()]
            if points:
                world_center = tuple((min(p[i] for p in points) + max(p[i] for p in points)) / 2 for i in range(3))
        return {"kind": kind, "channel": channel or "", "map": rig_map, "pivot": world_center, "axis": world_axis,
                "property": prop or "", "expression": reads, "file": relative}

    def _classify(self):
        """Cockpit parts named by the config's `cockpitObjects`, and meshes nobody sees: every surface fully
        transparent (FlightGear's click areas) or in the config's `dropObjects`."""
        cockpit = self.config.get("cockpitObjects", [])
        drop = self.config.get("dropObjects", [])

        def matches(item, patterns):
            node = item
            while node is not None:
                if any(fnmatch.fnmatch(node.name, pattern) for pattern in patterns):
                    return True
                node = node.parent
            return False

        for item in self.root.walk():
            if item.kind != "mesh":
                continue
            if cockpit and matches(item, cockpit):
                item.cockpit = True
            if drop and matches(item, drop):
                item.hidden, item.reason = True, "dropped by the import config"
            elif item.materials and item.mesh.surfaces and all(
                    item.materials[s.material].trans >= 0.99 for s in item.mesh.surfaces):
                item.hidden, item.reason = True, "fully transparent"

    def _override_joints(self):
        """The import config's `joints`: channel and map for joints the rules can't name, keyed by joint name."""
        overrides = self.config.get("joints", {})
        used = set()
        for item in self.root.walk():
            if item.kind == "joint" and item.name in overrides:
                item.joint.update({k: v for k, v in overrides[item.name].items() if k in ("channel", "map")})
                item.joint["overridden"] = True
                used.add(item.name)
        self.report["unusedOverrides"] = sorted(set(overrides) - used)
        self.report["unmapped"] = [u for u in self.report["unmapped"] if u["joint"] not in used]

    # Signs ---------------------------------------------------------------------------------------------------------

    _SIGNS = {  # channel: (component of the trailing edge's motion, wanted sign) in the FlightGear frame
        "surface.aileronL": (2, +1), "surface.aileronR": (2, +1), "surface.elevator": (2, +1),
        "surface.rudder": (1, +1), "surface.flaps": (2, -1),
    }

    def _check_signs(self):
        """formats.md §3.3 on the imported geometry: flip a ±1 channel's input if the surface moves the wrong way."""
        for item in self.root.walk():
            if item.kind != "joint" or item.joint["kind"] != "rotate" or item.joint["channel"] not in self._SIGNS:
                continue
            joint = item.joint
            points = [p for m in item.walk() if m.kind == "mesh" and m.visible() for p in m.world_vertices()]
            if not points:
                continue
            trailing = max(points, key=lambda p: p[0])  # x is aft
            angle = _interp(joint["map"], 1.0)
            moved = rotate_about(trailing, joint["pivot"], joint["axis"], angle)
            component, wanted = self._SIGNS[joint["channel"]]
            delta = moved[component] - trailing[component]
            if abs(delta) < 1e-6 or (delta > 0) == (wanted > 0):
                continue
            if joint["channel"] == "surface.flaps":
                self.report["signErrors"].append({"joint": item.name, "channel": joint["channel"], "delta": delta})
                continue
            joint["map"] = sorted([[-x, y] for x, y in joint["map"]])
            self.report["signFlipped"].append({"joint": item.name, "channel": joint["channel"]})


def _table(table, x):
    if x <= table[0][0]:
        return table[0][1]
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x <= x1:
            return y0 if x1 == x0 else y0 + (x - x0) / (x1 - x0) * (y1 - y0)
    return table[-1][1]


def _interp(pairs, x):
    return _table([tuple(p) for p in pairs], x)


def _walk(node: Node):
    yield node
    for child in node.children:
        yield from _walk(child)


def _rigid_inverse(m):
    r = [[m[j][i] for j in range(3)] for i in range(3)]  # transpose of the rotation
    t = [-sum(r[i][k] * m[k][3] for k in range(3)) for i in range(3)]
    return [r[0] + [t[0]], r[1] + [t[1]], r[2] + [t[2]], [0.0, 0.0, 0.0, 1.0]]


def _merge(source: Node, target: Node):
    """An <overlay>: its values replace the submodel's, node by node."""
    for child in source.children:
        node = target.child(child.name, child.index, create=True)
        if child.value:
            node.value = child.value
        if child.alias is not None:
            node.alias = child.alias
        _merge(child, node)
