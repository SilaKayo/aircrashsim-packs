# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Pack ids (docs/formats.md §2): letters, digits and _, starting with a letter. The id is the pack's folder on the
CDN, its manifest's id and the aircraft's id in the app, where it becomes an enum value and part of text keys, so
nothing else is allowed in it. An upstream keeps its own name in pins.json; the pack's id is chosen beside it."""

import re

PACK_ID_PATTERN = r"[A-Za-z][A-Za-z0-9_]*"
_PACK_ID = re.compile(PACK_ID_PATTERN)


class PackIdError(ValueError):
    pass


def is_pack_id(value) -> bool:
    return isinstance(value, str) and _PACK_ID.fullmatch(value) is not None


def suggest_pack_id(name: str) -> str:
    """An upstream folder's name as a pack id: upper case, every run of other characters one _ (c172p → C172P,
    737-800 → 737_800, which still needs the maker's letter in front: B737_800)."""
    return re.sub(r"[^A-Za-z0-9]+", "_", name or "").strip("_").upper()


def require_pack_id(value, where: str) -> str:
    """The value when it is a pack id, else PackIdError saying where it came from and what would do."""
    if is_pack_id(value):
        return value
    text = value if isinstance(value, str) else repr(value)
    hint = suggest_pack_id(text) if isinstance(value, str) else ""
    if hint[:1].isdigit():
        hint = f"put the maker's letter in front, as in B{hint}"
    elif hint:
        hint = f"for example {hint}"
    raise PackIdError(f"{where}: {text!r} is not a pack id (letters, digits and _, starting with a letter)"
                      + (f"; {hint}" if hint else ""))
