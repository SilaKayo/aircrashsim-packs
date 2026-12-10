# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""FlightGear PropertyList XML: the format of -set files, model XML and sound XML.

Read the way SimGear reads it, as far as an offline importer needs:

- An `include` attribute loads the named file into the element first; the element's own children then override it.
  A child without an `n` attribute takes the next index for its name within this element in this file, so the
  first <foo> of the including file replaces <foo n="0"> of the included one.
- An `alias` attribute makes the element read another path of the same tree.
- Include paths are tried relative to the including file's folder, then against the search roots: the aircraft's
  own folder answers for "Aircraft/<its folder name>/...".

Values stay text; get() converts on request.
"""

import xml.etree.ElementTree as ElementTree
from pathlib import Path


class PropsError(ValueError):
    pass


class Node:
    __slots__ = ("name", "index", "value", "attrs", "children", "alias", "parent")

    def __init__(self, name: str, index: int = 0, parent=None):
        self.name = name
        self.index = index
        self.value = ""
        self.attrs = {}
        self.children = []
        self.alias = None
        self.parent = parent

    def __repr__(self):
        return f"Node({self.path()!r}, {self.value!r})"

    def root(self):
        node = self
        while node.parent is not None:
            node = node.parent
        return node

    def path(self) -> str:
        parts = []
        node = self
        while node.parent is not None:
            parts.append(f"{node.name}[{node.index}]" if node.index else node.name)
            node = node.parent
        return "/" + "/".join(reversed(parts))

    def child(self, name: str, index: int = 0, create: bool = False):
        for node in self.children:
            if node.name == name and node.index == index:
                return node
        if not create:
            return None
        node = Node(name, index, self)
        self.children.append(node)
        return node

    def all(self, name: str) -> list:
        """Every child of that name, in document order."""
        return [node for node in self.children if node.name == name]

    def resolved(self):
        node = self
        seen = set()
        while node is not None and node.alias is not None:
            if id(node) in seen:
                raise PropsError(f"alias loop at {node.path()}")
            seen.add(id(node))
            node = _alias_target(node)
        return node

    def find(self, path: str):
        """The node at a path like "a/b[2]/c", relative to this node, or absolute from the root."""
        node = self.root() if path.startswith("/") else self
        for part in path.strip("/").split("/"):
            if not part or part == ".":
                continue
            if part == "..":
                node = node.parent if node is not None else None
                if node is None:
                    return None
                continue
            name, index = _split_index(part)
            node = node.resolved() if node is not None else None
            node = node.child(name, index) if node is not None else None
            if node is None:
                return None
        return node.resolved() if node is not None else None

    def text(self, path: str = "", default: str = "") -> str:
        node = self.find(path) if path else self.resolved()
        if node is None or (not node.value and node.children):
            return default
        return node.value if node.value != "" else default

    def number(self, path: str = "", default: float = 0.0) -> float:
        value = self.text(path, "")
        if value == "":
            return default
        lowered = value.strip().lower()
        if lowered in ("true", "false"):
            return 1.0 if lowered == "true" else 0.0
        try:
            return float(value)
        except ValueError:
            return default


def _alias_target(node: Node):
    """An alias names an absolute path, or a path relative to the aliasing node itself, as SimGear's getNode reads
    it: "../../params/x" on an animation's <property> climbs to the animation, then to the file's root."""
    return node.find(node.alias)


def _split_index(part: str):
    if part.endswith("]") and "[" in part:
        name, _, index = part[:-1].partition("[")
        return name, int(index)
    return part, 0


class PropsReader:
    """Reads PropertyList files. `search_roots` maps a path prefix such as "Aircraft/c172p" to a folder."""

    def __init__(self, search_roots: dict = None):
        self.search_roots = {prefix.strip("/"): Path(folder) for prefix, folder in (search_roots or {}).items()}
        self.missing = []  # include paths that couldn't be found, with the file that asked
        self.files_read = []

    def resolve(self, name: str, base_dir: Path):
        candidate = base_dir / name
        if candidate.is_file():
            return candidate
        stripped = name.lstrip("/")
        for prefix, folder in self.search_roots.items():
            if stripped == prefix or stripped.startswith(prefix + "/"):
                candidate = folder / stripped[len(prefix):].lstrip("/")
                if candidate.is_file():
                    return candidate
        return None

    def read(self, path, into: Node = None) -> Node:
        path = Path(path)
        root = into if into is not None else Node("")
        self._read_file(path, root, depth=0)
        return root

    def _read_file(self, path: Path, node: Node, depth: int):
        if depth > 32:
            raise PropsError(f"include depth exceeded at {path}")
        try:
            element = ElementTree.parse(path).getroot()
        except ElementTree.ParseError as error:
            raise PropsError(f"{path}: {error}") from None
        if element.tag != "PropertyList":
            raise PropsError(f"{path}: root is <{element.tag}>, not <PropertyList>")
        self.files_read.append(path)
        self._fill(element, node, path.parent, depth, path)

    def _include(self, name: str, node: Node, base_dir: Path, depth: int, asking: Path):
        target = self.resolve(name, base_dir)
        if target is None:
            self.missing.append((name, str(asking)))
            return
        self._read_file(target, node, depth + 1)

    def _fill(self, element, node: Node, base_dir: Path, depth: int, source: Path):
        if element.get("include"):
            self._include(element.get("include"), node, base_dir, depth, source)
        counters = {}
        for child in element:
            if not isinstance(child.tag, str):
                continue  # comments, processing instructions
            if child.get("omit-node", "").lower() in ("y", "yes", "true", "1"):
                # The element's own node is left out: its children land in this node.
                self._fill(child, node, base_dir, depth, source)
                continue
            if child.get("n") is not None:
                index = int(child.get("n"))
            else:
                index = counters.get(child.tag, 0)
            counters[child.tag] = max(counters.get(child.tag, 0), index + 1)
            target = node.child(child.tag, index, create=True)
            target.attrs.update({k: v for k, v in child.attrib.items() if k not in ("n", "include")})
            if child.get("alias") is not None:
                target.alias = child.get("alias")
            if len(child) or child.get("include"):
                self._fill(child, target, base_dir, depth, source)
            if child.text and child.text.strip():
                target.value = child.text.strip()
            elif not len(child) and not child.get("include") and target.alias is None:
                target.value = target.value or ""
        return node


# Conditions -------------------------------------------------------------------------------------------------------

class Undecided(Exception):
    """A condition uses something this evaluator doesn't know, such as an <expression>."""


def _operand(node: Node, state: Node, local_root: Node, defaulted: set):
    """A comparison operand, <property> or <value>, as text.

    A property with no value in `state` reads as 0, as FlightGear reads a property that doesn't exist; its path is
    added to `defaulted` so the importer can report what a decision rested on.
    """
    if node.name == "value":
        return node.value
    if node.name == "property":
        if node.alias is not None:
            target = _alias_target(node)
            path = target.value if target is not None else ""
        else:
            path = node.value
        found = state.find(path) if path else None
        if found is None or (found.value == "" and found.children) or (found.value == "" and found.alias is None):
            defaulted.add(path.lstrip("/"))
            return "0"
        return found.value
    raise Undecided(node.name)


def _compare(a: str, b: str):
    try:
        return (float(a) > float(b)) - (float(a) < float(b))
    except ValueError:
        a, b = a.strip().lower(), b.strip().lower()
        bools = {"true": "1", "false": "0"}
        a, b = bools.get(a, a), bools.get(b, b)
        try:
            return (float(a) > float(b)) - (float(a) < float(b))
        except ValueError:
            return (a > b) - (a < b)


_COMPARISONS = {
    "equals": lambda c: c == 0,
    "not-equals": lambda c: c != 0,
    "less-than": lambda c: c < 0,
    "less-than-equals": lambda c: c <= 0,
    "greater-than": lambda c: c > 0,
    "greater-than-equals": lambda c: c >= 0,
}


def evaluate(condition: Node, state: Node, local_root: Node = None, defaulted: set = None) -> bool:
    """Evaluate a SimGear <condition> (an implicit <and> of its children) against a property tree of known values.

    `local_root` resolves `alias` operands, which name a path in the model XML itself (its <params>).
    Properties without a value read as 0 and are added to `defaulted`. Raises Undecided on an unknown element.
    """
    local_root = local_root or condition.root()
    return _all(condition.children, state, local_root, defaulted if defaulted is not None else set())


def _all(nodes, state, local_root, defaulted):
    return all(_term(node, state, local_root, defaulted) for node in nodes)


def _term(node: Node, state: Node, local_root: Node, defaulted: set) -> bool:
    name = node.name
    if name in ("and", "condition"):
        return _all(node.children, state, local_root, defaulted)
    if name == "or":
        undecided = None
        for child in node.children:
            try:
                if _term(child, state, local_root, defaulted):
                    return True
            except Undecided as error:
                undecided = error
        if undecided:
            raise undecided
        return False
    if name == "not":
        return not _all(node.children, state, local_root, defaulted)
    if name == "property":
        value = _operand(node, state, local_root, defaulted)
        return _compare(value, "0") != 0 and value.strip().lower() not in ("", "false")
    if name in _COMPARISONS:
        operands = [child for child in node.children if child.name in ("property", "value")]
        if len(operands) != 2:
            raise Undecided(f"{name} with {len(operands)} operands")
        a = _operand(operands[0], state, local_root, defaulted)
        b = _operand(operands[1], state, local_root, defaulted)
        return _COMPARISONS[name](_compare(a, b))
    raise Undecided(name)
